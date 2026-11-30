# OCR - numeros medidos

Gerado por `bench/bench_ocr.py`. Documentos sinteticos com gabarito, CPU sem GPU, 1 pagina por documento.

## Camada de texto (PDF digital)

| metrica | valor |
|---|---|
| documentos | 4 |
| latencia media | 4.2 ms |
| latencia p95 | 10.2 ms |
| acerto nome | 100% |
| acerto cpf | 100% |
| acerto sei | 100% |
| acerto pa | 100% |

## OCR (PDF escaneado)

| metrica | valor |
|---|---|
| paginas processadas | 16 |
| latencia media por pagina | 4246 ms |
| latencia p95 | 7424 ms |
| leituras por pagina (media) | 1.00 |
| leitura utilizavel (cpf + processo) | 100% |
| paginas que o pipeline precisou girar | 0 |
| acerto nome | 88% |
| acerto cpf | 100% |
| acerto sei | 100% |
| acerto pa | 100% |

Rotacoes testadas: 0, 90, 180, 270.

| desenhado em | girado pelo pipeline | leituras | campos ok |
|---|---|---|---|
| 0 | 0 | 1 | sim |
| 90 | 0 | 1 | sim |
| 180 | 0 | 1 | sim |
| 270 | 0 | 1 | sim |
| 0 | 0 | 1 | sim |
| 90 | 0 | 1 | sim |
| 180 | 0 | 1 | sim |
| 270 | 0 | 1 | sim |
| 0 | 0 | 1 | sim |
| 90 | 0 | 1 | sim |
| 180 | 0 | 1 | sim |
| 270 | 0 | 1 | sim |
| 0 | 0 | 1 | sim |
| 90 | 0 | 1 | sim |
| 180 | 0 | 1 | sim |
| 270 | 0 | 1 | sim |
