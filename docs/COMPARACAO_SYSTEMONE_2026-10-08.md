# Comparação systemone — 2026-10-08 03:08 UTC

Amostra: 48 documentos reais, categoria mapeada para 13 buckets candidatos. Ground truth = concordância com o que o lfm2:24b já decidiu no banco, não verdade absoluta (ver docs/VOCABULARIO_CANDIDATO_2026-10-07.md §1).

| modelo | acurácia categoria | precisão tags | cobertura tags | latência categoria (mediana) | latência tags (mediana) | falhas |
|---|---|---|---|---|---|---|
| tev1:4b | 54% | 18% | 94% | 0.20s | 4.12s | 0 |
| nimble:9b | 60% | 18% | 92% | 0.78s | 17.62s | 0 |
