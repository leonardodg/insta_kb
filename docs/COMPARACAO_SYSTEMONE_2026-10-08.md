# Comparação systemone — 2026-10-08 04:26 UTC

Amostra: 129 documentos reais, categoria mapeada para 13 buckets candidatos. Ground truth = concordância com o que o lfm2:24b já decidiu no banco, não verdade absoluta (ver docs/VOCABULARIO_CANDIDATO_2026-10-07.md §1).

| modelo | acurácia categoria | precisão tags | cobertura tags | latência categoria (mediana) | latência tags (mediana) | falhas |
|---|---|---|---|---|---|---|
| tev1:4b | 63% | 15% | 88% | 0.21s | 2.73s | 2 |
| nimble:9b | 68% | 16% | 88% | 0.28s | 3.53s | 0 |
