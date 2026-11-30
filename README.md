# DocExtract Cloud

![CI](https://github.com/ManowTheusZica/docextract-cloud/actions/workflows/ci.yml/badge.svg) ![Python](https://img.shields.io/badge/python-3.12+-3776AB?logo=python&logoColor=white)

API que recebe um PDF/documento, extrai campos brasileiros (CPF, CNPJ, SEI, PA, CEP,
placa, datas) e devolve JSON estruturado com confianca por campo. Multi-usuario, com
autenticacao, historico, fila de processamento, metricas Prometheus e benchmark.

## O que funciona

- Cadastro e login com JWT (PBKDF2-SHA256 com salt por usuario)
- Upload e extracao com campos + score de confianca por campo
- Isolamento por usuario: cada um so ve os proprios documentos
- Fila em tres modos: `inline`, `thread` e **`redis`** (worker separado, escalavel)
- Worker sem estado: `python -m app.worker` (sobe quantas replicas quiser)
- `/metrics` no formato Prometheus (latencia por rota, uploads por tipo, resultado
  da extracao, profundidade da fila) - sem dependencia de `prometheus_client`
- `/jobs` e `/jobs/resumo` para painel e alerta (contagem por status, taxa de erro)
- **OCR de PDF escaneado** com deteccao de pagina girada (0/90/180/270) e motor plugavel
  (RapidOCR ou Tesseract) - ver [docs/OCR.md](docs/OCR.md)
- 46 testes automatizados (`pytest`)
- `docker-compose` com API + Postgres + Redis + 2 workers + Prometheus
- Benchmark real medido: **p95 do upload cai de 923 ms para 474 ms** ao tirar a
  extracao do caminho da request ([docs/BENCHMARK.md](docs/BENCHMARK.md))
- Benchmark de OCR medido: **100% de leitura utilizavel** em 16 paginas escaneadas
  (0/90/180/270), 4,2 s por pagina em CPU, camada de texto em 4,2 ms
  ([docs/OCR.md](docs/OCR.md))

## Rodando

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Modo simples (sem Postgres/Redis), so para testar:

```bash
DATABASE_URL=sqlite:///./local.db QUEUE_MODE=inline uvicorn app.main:app --port 8000
```

Com fila de verdade:

```bash
docker compose up -d db redis
DATABASE_URL=postgresql+psycopg://docextract:docextract@localhost:5432/docextract \
QUEUE_MODE=redis REDIS_URL=redis://localhost:6379/0 uvicorn app.main:app --port 8000
QUEUE_MODE=redis REDIS_URL=redis://localhost:6379/0 python -m app.worker
```

## OCR (PDF de scanner)

PDF de scanner nao tem camada de texto. Sem OCR o texto sai vazio e a extracao
falha calada - o pior tipo de erro. O pipeline resolve assim:

```
PDF -> camada de texto (pypdf)
        |
        +-- texto util? -> segue
        |
        +-- vazio/curto -> renderiza pagina (pymupdf, 200 dpi)
                            -> OCR
                            -> score de legibilidade
                            -> se ruim, testa 180, 90, 270 e fica com o melhor
```

Ligar o OCR:

```bash
pip install -r requirements-ocr.txt
OCR_ATIVO=1 python -m pytest tests/test_ocr.py -q
python bench/bench_ocr.py          # mede e reescreve docs/OCR.md
```

Variaveis: `OCR_ATIVO`, `OCR_DPI` (200), `OCR_MAX_PAGINAS` (0 = todas),
`OCR_ROTACAO_AUTO` (1), `OCR_MIN_CARACTERES` (40 - abaixo disso considera
documento escaneado).

Sem motor instalado nada quebra: a API devolve o texto que tinha e grava o
motivo em `meta.ocr_erro`. Nao existe texto inventado em nenhum caminho.

## Endpoints

- `GET  /health` - status do servico e modo da fila
- `GET  /metrics` - metricas Prometheus
- `POST /auth/register` - cria usuario
- `POST /auth/login` - devolve token JWT
- `POST /documents` - upload (multipart), responde `202`
- `GET  /documents` - lista documentos do usuario (paginado)
- `GET  /documents/{id}` - detalhe com campos extraidos
- `GET  /documents/{id}/job` - job daquele documento
- `GET  /jobs` - fila do usuario (`?status=queued|running|done|error`)
- `GET  /jobs/resumo` - contagem por status + taxa de erro

## Exemplo

```bash
TOKEN=$(curl -s -X POST localhost:8000/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"a@b.com","senha":"senha123"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s -X POST localhost:8000/documents \
  -H "Authorization: Bearer $TOKEN" \
  -F "arquivo=@oficio.pdf"
```

## Metricas (amostra real do `/metrics`)

```
docextract_http_requisicoes_total{metodo="POST",rota="/documents",status="202"} 20
docextract_http_duracao_segundos_bucket{rota="/documents",le="0.5"} 18
docextract_documentos_total{tipo="txt"} 20
docextract_fila_pendentes 0
```

## Decisoes que valem explicar em entrevista

- **Extracao por camadas**: PDF com camada de texto usa `pypdf`; quando nao ha texto,
  cai para OCR. Sempre retorna o que conseguiu, com confianca, em vez de falhar inteiro.
- **Score em vez de "girou ou nao"**: a correcao de rotacao compara a leitura normal com
  a girada usando palavras-chave + proporcao de letras. Assim a decisao e' medida, nao
  chutada - e o custo fica em 1 leitura por pagina no caminho bom.
- **OCR opcional, nunca obrigatorio**: se o motor nao estiver instalado, a API continua
  respondendo. Dependencia pesada em `requirements-ocr.txt`, fora do caminho principal.
- **Mascara antes da regex**: o numero SEI e mascarado antes de procurar CPF; sem isso
  `140.00386388/2026-87` virava falso positivo de CPF.
- **Fila por lista no Redis (`RPUSH`/`BLPOP`)** em vez de Celery: o payload e um JSON
  com o arquivo em base64, o worker fica sem estado e o restart dele nao perde trabalho.
  Celery traria broker + result backend + serializador para resolver um problema que
  aqui tem 40 linhas; se a carga crescer, o adapter e este arquivo.
- **Metricas a mao**: o formato de texto do Prometheus e simples e testavel; a API
  ficou sem dependencia extra e a contagem de requests ficou coberta por teste.
- **`/metrics` fora do rate limit e fora das proprias metricas**: senao o scrape do
  Prometheus infla o histograma e envenena o p95.
- **Benchmark versionado**: `bench/load.py` roda o mesmo cenario em qualquer modo de
  fila; a comparacao inline x thread esta em `docs/BENCHMARK.md`.

## Estrutura

```
app/
  config.py        variaveis de ambiente
  database.py      engine SQLAlchemy e sessao
  security.py      hash de senha e JWT
  extraction.py    texto do PDF: camada de texto -> OCR quando preciso
  ocr.py           render de pagina, motor plugavel, score e correcao de rotacao
  fields.py        regex e validacao de campos brasileiros
  metrics.py       contadores/histograma + exposicao Prometheus
  queueing.py      pipeline e publicacao (inline | thread | redis)
  queue_redis.py   publicar / consumir / profundidade
  worker.py        consumidor da fila
  models.py        User, Document, DocumentField, Job
  main.py          app, rate limit, metricas, lifespan
  routers/         auth.py, documents.py, jobs.py
bench/             load.py (carga), k6_upload.js e bench_ocr.py (acuracia + latencia)
observability/     prometheus.yml
tests/             46 testes
```

## Proximos passos

- Painel web para upload em lote consumindo `/jobs`
- Alertas no Prometheus (fila crescendo, taxa de erro)
- Deploy em VPS com CI/CD publicando imagem no GHCR
