# DocExtract Cloud

![CI](https://github.com/ManowTheusZica/docextract-cloud/actions/workflows/ci.yml/badge.svg) ![Python](https://img.shields.io/badge/python-3.12+-3776AB?logo=python&logoColor=white) ![Testes](https://img.shields.io/badge/testes-78-brightgreen)

SaaS de extracao de campos de documentos brasileiros (CPF, CNPJ, SEI, PA, CEP, placa,
datas). Recebe PDF, TXT ou planilha Excel, devolve JSON com confianca por campo e entrega o resultado por
**webhook assinado** para o sistema do cliente.

Nao e' um CRUD com upload: e' multi-tenant de verdade, com papeis, chaves de API com
cota e rate limit, armazenamento do original para reprocessar, auditoria de uso e
cobranca por plano.

## O que funciona (tudo coberto por teste)

**Produto**
- Organizacoes multi-tenant: documento, chave e webhook sempre filtrados por `org_id`
- Papeis `owner / admin / member / viewer` - viewer le, mas nao envia nem gerencia
- Convite por e-mail com token de uso unico (7 dias) e aceite vinculado ao e-mail
- Chaves de API `dx_live_...` guardadas **so' como hash**, com prefixo indexado,
  rotacao e revogacao; chave nunca gerencia a organizacao
- Cotas por plano checadas no upload: `402` com motivo (`quota_documentos`,
  `quota_paginas`, `quota_storage`) em vez de erro generico
- Rate limit por chave (120 free / 600 pro / 1200 business / 3000 enterprise;
  owner sem limite) com `429` e `Retry-After`
- Webhooks com assinatura HMAC-SHA256, retry em 5xx/timeout, sem retry em 4xx,
  e historico de cada entrega (`status`, `tentativas`, `erro`)
- Download do original + **reprocessar** sem o cliente reenviar arquivo
- Painel web em `/dashboard`: upload com progresso, metricas de cota, chaves (mostrada
  uma unica vez), webhooks, equipe e planos
- Cobranca em modo teste: upgrade so' por evento assinado em `/billing/webhook`,
  com validacao no formato do Stripe

**Infra**
- Fila em tres modos: `inline`, `thread` e **`redis`** (worker sem estado, escala horizontal)
- `/metrics` Prometheus feito a mao (latencia por rota, uploads, extracao, fila)
- Planilhas `.xlsx`, `.xlsm` e `.xls`: cada linha vira texto com rotulo de coluna
  (`CPF: 529.982.247-25`), entao o mesmo extrator de PDF acha CPF, SEI, PA, CEP e placa
- OCR de PDF escaneado com deteccao de pagina girada (0/90/180/270), motor plugavel
- `docker-compose` com API + 2 workers + Postgres + Redis + MinIO + Prometheus
- Migracao idempotente: `create_all` + `ALTER TABLE` para banco antigo, com backfill
  de workspace por usuario (nao perde documento existente)

## Numeros medidos

| O que | Resultado | Onde |
|---|---|---|
| Testes | **78 passando** (+1 skip), 8,4 s | `pytest` |
| p95 do upload | **923 ms -> 474 ms** ao tirar a extracao da request | [docs/BENCHMARK.md](docs/BENCHMARK.md) |
| OCR em pagina girada | **100%** de leitura utilizavel em 16 paginas (4 rotacoes) | [docs/OCR.md](docs/OCR.md) |
| Custo do OCR | 4,2 s/pagina em CPU vs 4,2 ms na camada de texto | [docs/OCR.md](docs/OCR.md) |
| Extracao real (txt de 102 chars) | 3 campos: CPF `1.0`, PA `0.9`, CEP `0.9` | execucao local |
| Cota free | 100 documentos e 500 paginas/mes; `402` no limite | `tests/test_saas.py` |

## Rodando em 30 segundos

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Abra `http://localhost:8000/dashboard`, crie a conta e arraste um PDF ou um XLSX.
Modo simples usa SQLite + fila inline + arquivo em disco: sem Docker, sem Redis.

Com a stack completa:

```bash
cp .env.example .env
docker compose up --build
# painel:     http://localhost:8000/dashboard
# docs:       http://localhost:8000/docs
# metricas:   http://localhost:8000/metrics
# MinIO:      http://localhost:9001
# Prometheus: http://localhost:9090
```

## Fluxo

```
cliente --POST /documents--> API --enfileira--> worker
                               |                  |
                               |            extrai campos
                               |                  |
                               +--202 + id---     +--> webhook assinado (HMAC)
                                                  +--> /jobs, /metrics
```

Dois jeitos de autenticar, um unico contexto:

```http
Authorization: Bearer <jwt>     # painel
X-API-Key: dx_live_...          # integracao servidor-a-servidor
X-Org-Slug: minha-empresa       # qual organizacao (quando o usuario tem varias)
```

## Exemplo (chave de API)

```bash
# 1. cria a chave no painel ou via API (aparece uma unica vez)
KEY=dx_live_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# 2. envia um documento
curl -X POST localhost:8000/documents \
  -H "X-API-Key: $KEY" \
  -F "arquivo=@oficio.pdf"

# 3. consulta o resultado
curl -s localhost:8000/documents/1 -H "X-API-Key: $KEY"
```

```json
{
  "id": 1,
  "filename": "oficio.pdf",
  "status": "ready",
  "pages": 1,
  "fields": [
    {"key": "cpf", "value": "12345678909", "confidence": 1.0},
    {"key": "pa", "value": "123/2026", "confidence": 1.0},
    {"key": "cep", "value": "01001000", "confidence": 0.9}
  ]
}
```

### Webhook na pratica

A entrega chega com `X-Docextract-Signature: sha256=...`. Validar em Python:

```python
import hashlib, hmac

def assinatura_valida(corpo: bytes, cabecalho: str, segredo: str) -> bool:
    esperado = "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecalho)
```

## Endpoints

**Documentos e jobs**

| Metodo | Rota | O que faz |
|---|---|---|
| POST | `/documents` | upload multipart, responde `202` (checa cota) |
| GET | `/documents` | lista da organizacao (`?limite=&pagina=&status=`) |
| GET | `/documents/{id}` | detalhe com campos e confianca |
| GET | `/documents/{id}/job` | status do processamento |
| GET | `/documents/{id}/file` | baixa o original guardado |
| POST | `/documents/{id}/reprocess` | roda de novo o pipeline |
| DELETE | `/documents/{id}` | apaga registro + arquivo |
| GET | `/jobs` | fila da organizacao |
| GET | `/jobs/resumo` | contagem por status |

**Organizacao**

| Metodo | Rota | O que faz |
|---|---|---|
| POST/GET | `/orgs` | cria / lista organizacoes do usuario |
| GET | `/orgs/current` | org + papel + uso do mes |
| PATCH | `/orgs/current` | renomeia (owner/admin) |
| GET | `/orgs/usage` | limites e consumo |
| GET/PATCH/DELETE | `/orgs/members[/{id}]` | lista, troca papel, remove |
| POST/GET/DELETE | `/orgs/invites[/{id}]` | convida, lista, cancela |
| POST | `/orgs/invites/accept` | aceita convite |

**Chaves, webhooks e cobranca**

| Metodo | Rota | O que faz |
|---|---|---|
| GET/POST | `/orgs/keys` | lista / cria (devolve a chave uma vez) |
| POST | `/orgs/keys/{id}/rotate` | revoga e emite nova |
| DELETE | `/orgs/keys/{id}` | revoga |
| GET/POST | `/orgs/webhooks` | lista / cria |
| PATCH/DELETE | `/orgs/webhooks/{id}` | atualiza / remove |
| GET | `/orgs/webhooks/{id}/deliveries` | historico de entregas |
| POST | `/orgs/webhooks/{id}/ping` | teste sincrono |
| GET | `/billing/planos` | planos assinaveis e limites |
| GET | `/billing/assinatura` | plano atual e uso |
| POST | `/billing/checkout` | intencao de compra (modo teste) |
| POST | `/billing/webhook` | evento assinado que troca o plano |
| GET | `/admin/orgs` | lista orgs e planos (token de admin) |
| POST | `/admin/orgs/{slug}/plano` | concede plano a mao (token de admin) |

## Planos

| | Free | Pro | Business | Enterprise | Owner |
|---|---|---|---|---|---|
| Preco | R$ 0 | R$ 79/mes | R$ 249/mes | R$ 899/mes | nao assina |
| Documentos/mes | 100 | 5.000 | 25.000 | 100.000 | ilimitado |
| Paginas/mes | 500 | 50.000 | 250.000 | 1.000.000 | ilimitado |
| Requisicoes/min | 120 | 600 | 1.200 | 3.000 | sem teto |
| Assentos | 3 | 25 | 100 | 500 | ilimitado |
| Webhooks | 1 | 10 | 50 | 200 | ilimitado |
| Armazenamento | 200 MB | 20 GB | 100 GB | 500 GB | ilimitado |

`owner` nao esta' a venda: e' o plano de quem opera o produto. Toda org criada por
um e-mail de `OWNER_EMAILS` vira owner automaticamente, e o endpoint `/admin`
(protegido por `X-Admin-Token`) concede qualquer plano a mao - util para fechar
Enterprise no telefone sem passar pelo Stripe.

```bash
curl -X POST localhost:8000/admin/orgs/minha-org/plano \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"plano": "enterprise"}'
```

## Decisoes que valem explicar em entrevista

O detalhamento (problema -> decisao -> trade-off -> numero) esta em
**[docs/DECISOES.md](docs/DECISOES.md)**. Resumo:

- **Escopo por `org_id` em toda query**, com `404` em vez de `403` para nao confirmar
  que o id existe em outro tenant: vazamento entre clientes e' o bug mais caro possivel.
- **Cota calculada dos proprios documentos**, sem contador paralelo para desincronizar.
  Trade-off aceito: a cota de paginas e' checada no upload, entao um arquivo grande pode
  passar do teto por 1 documento - melhor que recusar um job ja' processado.
- **Chave de API so' como hash + prefixo indexado**: nao da' para vazar a chave a partir
  do banco, e a busca continua O(1) pelo prefixo.
- **Webhook assinado com retry seletivo**: 5xx/timeout tenta 3x, 4xx nao repete (erro do
  cliente, insistir so' queima tempo). Historico existe para o cliente provar a falha.
- **Cobranca sem chamada externa em teste**: o que troca plano e' evento assinado, igual
  em producao; a diferenca e' o segredo local. Testavel e honesto.
- **Painel servido pela API**: uma pagina, mesma origem, sem CORS nem build de front.
  Menos peca movel para painel interno; se virar produto, entra Next.js.
- **Migracao sem Alembic**: 3 colunas novas e uma tabela por recurso. `ALTER TABLE`
  idempotente + backfill resolve. Trocar por Alembic quando o schema comecar a doer.

## Estrutura

```
app/
  tenancy.py       contexto unico (JWT ou API key), papeis, rate limit por chave
  quota.py         planos, uso do mes, 402 com motivo
  storage.py       original em none | disk | s3 (download e reprocess)
  webhooks.py      assinatura HMAC, retry seletivo, historico
  migrations.py    create_all + ALTER TABLE + backfill de workspace
  models.py        Organization, Membership, ApiKey, Invite, Webhook, Document...
  main.py          app, rate limit, metricas, lifespan, /dashboard
  static/          painel de uma pagina (HTML+JS, sem build)
  routers/         auth, documents, jobs, orgs, keys, webhooks, billing
bench/             load.py (carga), k6_upload.js, bench_ocr.py
docs/              BENCHMARK.md, OCR.md, DECISOES.md
tests/             78 testes (API, OCR, limites, metricas, SaaS, migracao)
```

## Proximos passos

- Deploy em VPS com GHCR + CI/CD e Postgres gerenciado
- Sessao real do Stripe (o webhook ja' esta pronto e testado)
- Alerta Prometheus: fila crescendo e taxa de erro por organizacao
- Rate limit distribuido em Redis (hoje e' por processo)
