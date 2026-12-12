| Setup | Model | Chunk tokens / min chars | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc | Index time | Query p50 / p95 | DB size |
|---|---|---|---|---|---|---|---|---|---|---|---|
| bge | bge-small-en-v1.5 | 500 / 200 | 2187 | 0.938 | 0.849 | 1.000 | 0.818 | 0.750 | 214 s | 14 / 16 ms | 8 MB |
| arctic-xs | snowflake-arctic-embed-xs | 500 / 200 | 2187 | 0.938 | 0.789 | 1.000 | 0.818 | 0.500 | 115 s | 13 / 15 ms | 8 MB |
| minilm | all-MiniLM-L6-v2 | 500 / 200 | 2187 | 0.875 | 0.751 | 0.905 | 0.818 | 0.250 | 55 s | 13 / 14 ms | 8 MB |
| bge-300 | bge-small-en-v1.5 | 300 / 200 | 2530 | 0.938 | 0.876 | 1.000 | 0.818 | 0.875 | 263 s | 16 / 20 ms | 8 MB |
| bge-800 | bge-small-en-v1.5 | 800 / 200 | 2074 | 0.969 | 0.850 | 1.000 | 0.909 | 0.750 | 238 s | 16 / 18 ms | 8 MB |
| bge-min0 | bge-small-en-v1.5 | 500 / 0 | 2215 | 0.938 | 0.870 | 1.000 | 0.818 | 0.750 | 256 s | 17 / 19 ms | 8 MB |

BM25 over the same chunks (keyword baseline):

| Setup | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc |
|---|---|---|---|---|---|---|
| bge | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| arctic-xs | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| minilm | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| bge-300 | 2530 | 0.875 | 0.763 | 1.000 | 0.636 | 0.625 |
| bge-800 | 2074 | 0.844 | 0.780 | 0.952 | 0.636 | 0.625 |
| bge-min0 | 2215 | 0.844 | 0.773 | 0.952 | 0.636 | 0.750 |
