# syntax=docker/dockerfile:1
FROM python:3.12.14-slim-trixie@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f AS build
RUN apt-get update && apt-get install -y --no-install-recommends g++ git binutils curl ca-certificates && \
    gcc --version && git --version && python3 --version
WORKDIR /source/kg7hf-110a-x86
COPY workloads/mars-suite/kg7hf-110a-x86/build-requirements.txt .
RUN python3 -m pip download --only-binary=:all: --no-deps --require-hashes -r build-requirements.txt -d /wheels && \
    python3 -m pip install --no-index --no-deps --require-hashes --find-links /wheels -r build-requirements.txt
COPY workloads/mars-suite/kg7hf-110a-matrix /source/kg7hf-110a-matrix
ENV ROOT=/stage/110a-matrix-extension
RUN curl -fsSL https://github.com/user-attachments/files/36494390/110a-matrix-extension.zip -o /matrix.zip && \
    python3 -B ../kg7hf-110a-matrix/packet.py stage /matrix.zip /stage
RUN python3 -B ../kg7hf-110a-matrix/build.py "$ROOT" --root /build --fetch --jobs 3
RUN python3 -B "$ROOT/reproduce/build_signal_lab.py" --root /build --fetch --jobs 3
RUN --network=none python3 -I -B "$ROOT/reproduce/matrix.py" plan --tools /build/bin \
    --campaign /build/src/modem-workspace/tests/campaign --design "$ROOT/reproduce/base-cases.csv" --out /design
COPY workloads/mars-suite/kg7hf-110a-x86/build_spool.py workloads/mars-suite/kg7hf-110a-x86/signal-lab-spool.patch ./
RUN --network=none python3 -B build_spool.py /build
COPY workloads/mars-suite/kg7hf-110a-x86/bundle.py workloads/mars-suite/kg7hf-110a-x86/replay.py workloads/mars-suite/kg7hf-110a-x86/job.yaml ./
RUN --network=none python3 -B bundle.py /matrix.zip /build /design /wheels/numpy-*.whl /kg7hf-110a-x86.zip

FROM scratch
COPY --from=build /kg7hf-110a-x86.zip /
