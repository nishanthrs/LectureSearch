# LectureSearch

Website to help you find spoken words in the exact timestamp of video lectures and answer questions based on information in the video

## Structure
1. Backend Web Server
    * Written in C++ using Drogon (`backend/`, see `backend/README.md` and `backend/WEB_SERVER_DESIGN.md`)
2. Frontend
    * Written with Next.js + TypeScript
3. ETL Pipeline
    * Audio transcription pipeline (`transcription_pipeline/audio/`; Modal autoscaling GPU batch transcription in [`audio/MODAL.md`](transcription_pipeline/audio/MODAL.md))
    * Web page scraping pipeline (`transcription_pipeline/webpages/`)
    * Book extraction pipeline for EPUB + PDF (`transcription_pipeline/epub/`)
    * Upload to search index (and future vector index) via CLI
    * Will be productionized as async job / pipeline on GPU workers

## System Design

![LectureSearch System Design](Lecturesearch_System_Design.png "LectureSearch System Design")

1. The backend or some script generates a task. Each task contains a set of playlist or video links.
2. The transcription pipeline consists of three main steps:
    * **Partition Links:** For a given task, the playlist and video links are partitioned into groups of 5-10 and written to a set of files via a Bash script. The links have to be partitioned b/c many machines don't have the compute/memory/storage resources to download and store and transcribe hundreds to thousands of videos at once (each link can be a playlist with tens of videos). If all the links are processed at once, they can run out of disk space, throttle the CPU during transcription, and run out of memory.
    * **Transcription:** The transcription bash script goes through each file serially and downloads, processes, and transcribes the videos from the links. The transcribed text is written to SRT files.
    * **Upload to Search Index:** The transcribed text is then uploaded to a search index. For this project, we're using Typesense.
    * This can be deployed to a pipeline manager (Airflow or Windmill) for easy tracking and backfilling.
3. If we want to scale up the workers, we can manage and deploy them via Kubernetes. Since these are ML workloads, we can optimize it even further to run on the [GPU cloud](https://vast.ai/docs/overview/introduction).

*NOTE: This is definitely a bit overengineered for our limited scale, but the main purpose of this project is to be a learning exercise in ML inference and distributed computing.*

## TODO

- [ ] **P0**: Scale up the transcription and embedding pipelines with GPU workers in K8s and web scraping/book extraction pipelines with CPU workers in K8s
- [ ] **P0**: Avoid YouTube bot detection when downloading videos with `yt-dlp` on Modal CPU workers (`Sign in to confirm you're not a bot`) — see [Errors Encountered](transcription_pipeline/audio/MODAL.md#errors-encountered) for possible solutions (cookies via Modal Secret/Volume, PO-token provider, residential proxy, or decoupled downloading)
- [ ] **P0**: Add more data sources to index
  - [x] Podcast transcription/scraping
    - Input: youtube video links
  - [x] Web page scraping
    - Input: web pages
  - [x] EPUB and PDF books
    - Input: local epub and pdf files
    - [ ] Can extend this to automatically download and fetch epub files of books (given a book title) or online links to pdf files
- [ ] **P0**: Add embedding workers and index in Typesense to support semantic retrieval
  - Use [Qwen3 embedding model](https://huggingface.co/Qwen/Qwen3-Embedding-8B)
- [ ] **P0**: More robust search ranking:
  - Run 3 searches in parallel:
    - Keyword/fuzzy search
    - BM25 retrieval
    - Embedding retrieval via cosine similarity (chunks are 256 tokens long; 1K-1.2K characters)
  - Merge results and remove common results (find duplicates via content hash or metadata)
  - Rerank everything and compute a final score via a value model (e.g. `0.6*reranker + 0.4*original_score`)
    - Run through a fine-tuned version of [bge-reranker](https://huggingface.co/BAAI/bge-reranker-v2-m3)
    - Finetune process:
      - [Online] Sample real queries and results
      - [Offline] Generate synthetic data and ranked results
      - Have LLM grade how relevant each result is
      - Finetune the model with good results (top ranked results from query) and bad results (random results) via [this recipe](https://huggingface.co/BAAI/bge-reranker-v2-m3#fine-tune)
  - *OPTIONAL: we can also feed this data into a LLM to then develop a fully-fledged Q&A tool to answer full questions instead of just providing sources. We can also leverage this in queries to transcribe videos like "index all the cppcon videos that talk about low latency optimizations".*
- [ ] **P1**: Add profiling and logging of performance stats to observability tools (Prometheus)
- [ ] **P1**: Deploy the transcription pipeline as an Airflow pipeline
