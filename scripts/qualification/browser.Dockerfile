FROM mcr.microsoft.com/playwright:v1.66.1-noble@sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199
RUN npm install -g @playwright/cli@0.1.27 --no-fund --no-audit && playwright-cli --version
WORKDIR /tmp
