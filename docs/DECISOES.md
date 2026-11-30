# Decisoes de projeto (problema -> decisao -> trade-off -> numero)

Documento para entrevista, nao para enfeitar README. Cada bloco tem o problema real,
o que foi decidido, o que se perdeu e o numero que sustenta a escolha.

---

## 1. Multi-tenant: escopo por `org_id` em toda consulta

**Problema.** No v2 o isolamento era por `user_id`. Produto com plano pago precisa de
time: mesma empresa, varias pessoas, um so' conjunto de documentos. Trocar isso depois
de vender e' cirurgia aberta.

**Decisao.** Toda entidade de negocio (documento, chave, webhook, convite) pertence a
`Organization`. `Contexto` resolve o tenant uma vez por request - por JWT ou por API key -
e cada query filtra `Document.org_id == ctx.org.id`. Documento de outro tenant responde
**404**, nao 403: 403 confirma que o id existe.

**Trade-off.** `documents.user_id` continua existindo (dono de registro/compatibilidade),
entao o schema tem dois campos de dono. Documentado em `models.py`; remover exigiria
migracao destrutiva que nao compensa agora.

**Numero.** `tests/test_saas.py::test_documento_de_outra_org_da_404` cobre o caminho.
62 testes passando; suite completa em 7,5 s.

---

## 2. Papeis sem framework de permissao

**Problema.** RBAC com lib (Casbin, OPA) para quatro papeis e sete recursos e' mais
configuracao do que codigo, e mais um servico para cair em producao.

**Decisao.** Quatro papeis (`owner`, `admin`, `member`, `viewer`) e tres funcoes:
`exigir_escrita`, `exigir_gestao`, `exigir_dono`. Chave de API so' pode ser `member` ou
`viewer` - uma chave vazada nao expulsa ninguem nem troca plano.

**Trade-off.** Permissao por recurso (ex: "esse membro so' ve o proprio documento") nao
existe. Se aparecer cliente pedindo, o caminho e' adicionar escopo na query, nao trocar
de framework.

**Numero.** Viewer: leitura 200, upload 403, criacao de chave 403 -
`test_convite_aceito_vira_viewer_sem_escrita`. Owner unico nao pode se rebaixar: 409.

---

## 3. Chave de API: hash + prefixo

**Problema.** Guardar a chave em texto no banco transforma um dump em acesso total. Mas
buscar por hash puro exige varrer a tabela inteira.

**Decisao.** Formato `dx_live_<prefixo8><segredo>`. O prefixo e' indexado, o hash SHA-256
da chave completa e' unico. Busca pelo prefixo (poucos candidatos) + comparacao em tempo
constante (`hmac.compare_digest`). A chave completa aparece uma unica vez, na criacao.

**Trade-off.** Nao da' para "ver a chave de novo" nem recuperar - so' rotacionar. E' o
comportamento correto (Stripe, GitHub fazem igual), mas gera suporte: o usuario perde a
chave e precisa criar outra.

**Numero.** Rotacao invalida a antiga na hora: 401 no teste
`test_rotacao_invalida_chave_antiga`.

---

## 4. Cota derivada dos documentos, sem contador

**Problema.** Contador de uso em paralelo desincroniza (documento apagado, job falhou,
retry) e vira divergencia de cobranca.

**Decisao.** Uso do mes = `COUNT` + `SUM(pages)` + `SUM(size_bytes)` dos documentos da
org no mes corrente. Uma fonte de verdade so'.

**Trade-off.** Consulta agregada a cada upload (barato com indice em `org_id`; em volume
grande, materializar por mes). E a cota de paginas e' checada no upload: um PDF de 200
paginas pode estourar o teto de 500 por 1 documento. Preferimos isso a recusar trabalho
que ja' foi processado.

**Numero.** Plano free: 100 documentos / 500 paginas / 200 MB. No limite, `402` com
`{"code": "quota_documentos", "limite": 100}` - `test_cota_de_documentos_retorna_402`.

---

## 5. Rate limit por chave em memoria

**Problema.** O limite global por IP nao protege o cliente pagante: dez integracoes atras
do mesmo NAT compartilham a cota, e uma chave abusiva derruba as outras.

**Decisao.** Janela deslizante de 60 s por prefixo de chave, limite do plano (60/600 rpm),
`429` com `Retry-After: 60`.

**Trade-off.** E' por processo: com 4 workers, o limite efetivo e' 4x. Em producao de
verdade isso vai para Redis (`INCR` com TTL). Esta escrito no README e no codigo - nao
escondido.

**Numero.** 60 req/min no free, 600 no pro (`app/quota.py`).

---

## 6. Webhook assinado com retry seletivo

**Problema.** Integracao que "avisa quando termina" sem assinatura e' um vetor: qualquer
um descobre a URL e injeta evento falso. E sem retry, um deploy do cliente perde o evento.

**Decisao.** `POST` com `X-Docextract-Signature: sha256=HMAC(corpo_cru, segredo)`.
Ate 3 tentativas com backoff curto em 5xx/timeout; **4xx nao repete** (o problema e' do
cliente, insistir so' queima tempo e enche o log). Cada tentativa vira uma linha em
`webhook_deliveries` com status, numero de tentativas e erro.

**Trade-off.** Entrega e' no maximo 3x: sem fila de retry persistente, um cliente offline
por horas perde o evento (mas ve no historico e pode reprocessar). Ordenacao nao e'
garantida com varios workers.

**Numero.** Teste real com servidor HTTP local: assinatura confere byte a byte e a
entrega fica registrada com `status_code=200`, `ok=true`.

---

## 7. Cobranca em modo teste, mas o caminho critico e' o real

**Problema.** Integrar Stripe de verdade exige chave, produto criado, webhook publico.
Isso nao pode bloquear a construcao do resto.

**Decisao.** `POST /billing/checkout` devolve a intencao e o exemplo de evento. Quem troca
de plano e' `POST /billing/webhook`, que **valida assinatura no formato do Stripe**
(`t=...,v1=...`, HMAC de `timestamp.corpo`, tolerancia de 300 s). Nada de "endpoint que
muda plano se voce mandar um JSON".

**Trade-off.** Nao existe sessao real de checkout: falta `STRIPE_SECRET_KEY` e a chamada
externa. O que daria trabalho descobrir depois (validacao e efeito do evento) ja' esta
pronto e testado.

**Numero.** Assinatura errada -> 400; assinatura valida troca `free` -> `pro` e o limite
de documentos salta de 100 para 5.000 (`test_webhook_de_cobranca_troca_plano`).

---

## 8. Guardar o arquivo original (com modo `none`)

**Problema.** Sem o original nao da' para reprocessar depois de corrigir o parser, nem
para o cliente baixar o que enviou. Mas guardar PDF em disco local nao escala.

**Decisao.** Tres modos: `none`, `disk` (default em dev) e `s3` (MinIO no compose).
A chave do objeto e' derivada do hash, entao reenvio do mesmo arquivo nao duplica storage.

**Trade-off.** Custo de storage entra na cota e um arquivo orfao pode sobrar se o delete
falhar no meio (o registro sai, o objeto fica; limpeza por job futuro).

**Numero.** Upload -> download devolve os mesmos bytes; reprocessar volta o job para
`done` sem reenvio (`test_upload_guarda_arquivo_e_permite_download`).

---

## 9. Migracao sem Alembic

**Problema.** Bancos existentes (v2) nao tem `org_id`, `uploaded_by` nem `storage_key`.
`create_all` cria tabela nova, mas nao altera tabela velha.

**Decisao.** `create_all` + `ALTER TABLE ... ADD COLUMN` idempotente (checa colunas via
`inspect`) + backfill: cada usuario antigo ganha um workspace e seus documentos orfaos
entram nele. Roda no startup, sem passo manual.

**Trade-off.** Nao cobre rename, drop nem alteracao de tipo. Quando o schema comecar a
mudar de forma destrutiva, entra Alembic. Hoje seria cerimonia para 3 colunas.

**Numero.** `tests/test_migracoes.py`: banco no esquema v2 com 1 usuario e 1 documento
-> 3 colunas adicionadas, 1 organizacao criada, 1 documento migrado, vinculo `owner`;
rodar a migracao de novo nao altera nada (idempotente).

---

## 10. Painel servido pela propria API

**Problema.** Next.js + build + CORS + deploy separado para um painel interno de uma
tela e' tres pecas moveis a mais para o mesmo resultado.

**Decisao.** Uma pagina HTML+JS em `app/static/dashboard.html`, servida em `/dashboard`.
Mesma origem (sem CORS), sem build, sem dependencia de CDN.

**Trade-off.** Sem componentizacao, sem SSR, e o arquivo passa de 700 linhas. Se virar
produto com tela de marketing, o caminho e' Next.js consumindo a mesma API (que ja' esta
pronta e documentada em `/docs`).

**Numero.** Verificado em navegador real: cadastro -> `owner`/`FREE` -> upload -> linha
na tabela com status `pronto` -> chave criada no modal -> webhook, equipe e planos
renderizando sem erro de console.

---

## 11. Ilimitado e' `None`, nao um numero grande

**Problema.** O dono do produto nao pode ter teto. O atalho tentador e' `doc_mes =
1_000_000_000` e seguir com a mesma comparacao em todo lugar.

**Decisao.** Limite `None` significa "sem teto": a checagem de cota e' literalmente
pulada, o JSON sai com `null` e o painel mostra `infinito`. Um numero gigante seria
mentira com cara de verdade - e um dia alguem bate nele.

**Trade-off.** Todo consumidor de `limites_do_plano()` precisa tratar `None`; sao tres
funcoes (`resumo_uso`, `verificar_cota_documento`, `verificar_cota_recurso`) e o
rate limit. Em troca, o dono nao aparece em nenhum relatorio de "usou 100% da cota".

**Numero.** Teste `test_dono_passa_de_cota_e_de_assentos` cria 5 chaves (free permite 3)
e 4 documentos na mesma org e passa; a mesma org com plano free devolve 402 na chave 4.

---

## 12. Plano do dono por e-mail, e nao por "primeiro usuario"

**Problema.** "O primeiro que se cadastrar vira admin" quebra em qualquer deploy com
banco reaproveitado e e' um presente para quem descobrir a URL antes de voce.

**Decisao.** `OWNER_EMAILS` (env, lista separada por virgula) define quem nasce com
plano `owner`. A verificacao roda em `contexto()` e em `/auth/register`, e so' grava
quando muda algo.

**Trade-off.** Trocar de e-mail exige mexer no ambiente e reiniciar. Para concessao
avulsa (cliente fechou Enterprise no telefone) existe `POST /admin/orgs/{slug}/plano`
com `X-Admin-Token`; sem `ADMIN_TOKEN` definido o router responde 404 - endpoint
administrativo nao fica aberto por esquecimento.

**Numero.** 9 testes em `tests/test_planos.py` cobrem: owner sem teto, owner barrado no
checkout (409), 4 planos assinaveis na ordem certa, checkout business (R$ 249), token
errado (403), plano invalido (400) e org inexistente (404).

---

## 13. Planilha passa pelo mesmo extrator do PDF

**Problema.** Todo orgao publico manda planilha, e o produto so' aceitava PDF/TXT. Jogar
o `.xlsx` num extrator de PDF nao funciona: o binario comprimido vira lixo.

**Decisao.** `openpyxl` (xlsx/xlsm) e `xlrd` (xls) leem as celulas, e cada linha e'
serializada como `CPF: 529.982.247-25 | SEI: 140.12345678/2026-00`. A primeira linha,
quando parece cabecalho (2+ rotulos de texto), vira o nome das colunas. `paginas` = numero
de abas. O texto resultante entra no MESMO `extrair_campos()` do PDF - zero regex novo.

**Trade-off.** Planilha grande vira texto grande; o teto hoje e' o `MAX_UPLOAD_MB` (10 MB)
e a leitura e' streaming por aba (`read_only=True`). Se virar uso real, entra paginacao
por linhas e `pages` passa a contar blocos de 1.000.

**Numero.** `tests/test_excel.py` sobe um XLSX real de 3 linhas e devolve 12 campos:
3 CPF, 3 SEI, 3 PA e 3 CEP. O rotulo tambem corrigiu um bug antigo: `PA_RE` capturava
`5678/2026` de dentro do SEI; agora `PA:` tem prioridade e o SEI e' mascarado antes.

---

## O que NAO foi feito (e o motivo)

- **E-mail de convite**: o token volta na resposta e aparece no painel. Enviar e-mail
  exige SMTP/Resend + template + bounce handling; o convite em si ja' funciona e esta
  testado.
- **Alembic**: ver item 9.
- **Rate limit distribuido**: ver item 5. Depende de Redis e de decidir a chave de janela.
- **Sessao real do Stripe**: ver item 7.
- **Teste de carga do fluxo SaaS**: o `bench/k6_upload.js` mede upload, nao o caminho
  multi-tenant com chave. Proximo passo natural.
