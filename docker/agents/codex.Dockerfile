FROM bench-clear/runner:latest

USER root
RUN npm install -g @openai/codex
USER runner

WORKDIR /workspace
