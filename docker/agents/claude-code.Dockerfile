FROM bench-clear/runner:latest

USER root
# Anthropic publishes Claude Code via npm
RUN npm install -g @anthropic-ai/claude-code
USER runner

# Honor HTTPS_PROXY from the run network
ENV HTTPS_PROXY="" HTTP_PROXY=""
WORKDIR /workspace
