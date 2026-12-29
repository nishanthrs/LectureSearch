# LectureSearch

Website to help you find spoken words in the exact timestamp of video lectures
In the first version, you'll be able to search through MIT OCW videos for course 6 (Electrical Engineering & Computer Science) and 18 (Mathematics).

## Structure
1. Backend Web Server
    * Written in C++ using Drogon (`backend/`, see `backend/README.md` and `backend/WEB_SERVER_DESIGN.md`)
2. Frontend
    * Written with Next.js + TypeScript (`frontend/`, see `frontend/README.md`)
3. ETL Pipeline
    * Will be productionized as async job/pipeline on workers

## System Design

![LectureSearch System Design](LectureSearch_System_Design.png "LectureSearch System Design")

1. The backend or some script generates a task. Each task contains a set of playlist or video links.
2. Async workers pull the task from the task queue when the queue is not empty and when the workers are available.
3. To reduce cost, we use [Fly.io lightweight VMs as workers that boot up (< 500 ms)](https://fly.io/blog/python-async-workers-on-fly-machines/) only when there's a task and shuts down when it's finished processing the task. *That way, we reduce idle time and only pay for resources when they're actually doing work.*
4. The transcription pipeline consists of three main steps:
    * **Partition Links:** For a given task, the playlist and video links are partitioned into groups of 5-10 and written to a set of files via a Bash script. The links have to be partitioned b/c many machines don't have the compute/memory/storage resources to download and store and transcribe hundreds to thousands of videos at once (each link can be a playlist with tens of videos). If all the links are processed at once, they can run out of disk space, throttle the CPU during transcription, and run out of memory.
    * **Transcription:** The transcription bash script goes through each file serially and downloads, processes, and transcribes the videos from the links. The transcribed text is written to SRT files.
    * **Upload to Search Index:** The transcribed text is then uploaded to a search index. For this project, we're using Typesense.
    * This can be deployed to a pipeline manager (Airflow or Windmill) for easy tracking and backfilling.
5. If we want to scale up the workers, we can manage and deploy them via Kubernetes. Since these are ML workloads, we can optimize it even further to run on the [GPU cloud](https://vast.ai/docs/overview/introduction) and transcribe via the [FasterWhisper framework](https://github.com/SYSTRAN/faster-whisper).

NOTE: This is definitely a bit overengineered for our limited scale, but the main purpose of this project is to be a learning exercise in ML inference and distributed computing.

## TODO

- [ ] **P0** — Scale up the transcription pipeline with GPU workers in Kubernetes
- [ ] **P1** — Add profiling and logging of performance stats to observability tools (Prometheus)
- [ ] **P1** — Deploy the transcription pipeline as an Airflow pipeline
