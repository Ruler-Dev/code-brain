FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install --yes --no-install-recommends bash ca-certificates git ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 65532 worker

USER 65532:65532
WORKDIR /workspace
ENTRYPOINT []
CMD ["/bin/bash", "--noprofile", "--norc"]
