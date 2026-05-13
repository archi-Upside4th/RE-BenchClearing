FROM bench-clear/runner:latest

USER root
RUN npm install -g opencode
USER runner

WORKDIR /workspace
