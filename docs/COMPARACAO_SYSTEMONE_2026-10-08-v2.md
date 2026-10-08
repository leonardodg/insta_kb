# Comparação systemone — 2026-10-08 04:47 UTC

Amostra: 123 documentos reais, categoria mapeada para 13 buckets candidatos. Ground truth = concordância com o que o lfm2:24b já decidiu no banco, não verdade absoluta (ver docs/VOCABULARIO_CANDIDATO_2026-10-07.md §1).

| modelo | acurácia categoria | precisão tags | cobertura tags | latência categoria (mediana) | latência tags (mediana) | falhas |
|---|---|---|---|---|---|---|
| tev1:4b | 63% | 33% | 89% | 0.20s | 1.35s | 0 |
| nimble:9b | 70% | 31% | 86% | 0.26s | 1.70s | 0 |
