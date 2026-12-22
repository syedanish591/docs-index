Most RAG demos show an answer and a list of sources. They don't show which sentence the answer rests on, and nothing stops the model citing a page it never read.

I built docs-index to fix that. It indexes a folder (Markdown, PDF, DOCX, XLSX), keeps the index in sync as files change, and answers over MCP and a small web page. The model proposes quotes; the code checks each one against the source and drops any that aren't there. If the documents don't answer, it says "Not found."

What I measured (FastAPI docs, 41 dev questions, 10 held out): right file in the top 5 for 94%, right section for 88%, 0 invalid citations.

What doesn't work, which I'd rather you read here than find yourself: two-document questions find the right section only 44% of the time, and a verified quote proves the quote exists, not that it supports the claim.

The public demo runs on AWS Lambda for $0, with per-visitor limits and a circuit breaker.

Built with Claude Code as a pair programmer.

Demo: https://l6e5p523ebhqz3imhu7mkbbita0gcuzj.lambda-url.ap-south-1.on.aws/
Code and write-up: https://github.com/syedanish591/docs-index

#RAG #MCP #Python #AWSLambda
