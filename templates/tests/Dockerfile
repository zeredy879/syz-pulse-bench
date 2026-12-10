FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      qemu-system-x86 \
      gcc-x86-64-linux-gnu \
      libc6-dev-amd64-cross \
      xz-utils gzip curl python3 file ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tests
COPY . /tests/
COPY assets/ /tests/assets/
RUN python3 /tests/fetch_assets.py

CMD ["sleep", "infinity"]
