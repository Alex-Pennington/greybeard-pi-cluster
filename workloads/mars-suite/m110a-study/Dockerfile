# syntax=docker/dockerfile:1
FROM python:3.12.14-slim-trixie@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f AS toolchain
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    g++ g++-14=14.2.0-19 git binutils=2.44-3 curl ca-certificates g++-aarch64-linux-gnu \
    g++-14-aarch64-linux-gnu=14.2.0-19cross1 binutils-aarch64-linux-gnu=2.44-3 \
    libc6-dev=2.41-12+deb13u6 libc6-dev-arm64-cross=2.41-11cross1 && rm -rf /var/lib/apt/lists/*
WORKDIR /work
ENV STUDY=/work/intake/workloads/mars-suite/m110a-study PYTHONDONTWRITEBYTECODE=1
COPY workloads/mars-suite/kg7hf-110a-x86/build-requirements.txt /requirements.txt
COPY workloads/mars-suite/m110a-study/arm-wheel.txt /arm-wheel.txt
RUN python3 -m pip download --only-binary=:all: --no-deps --require-hashes -r /requirements.txt -d /wheels && \
    python3 -m pip install --no-cache-dir --no-index --no-deps --require-hashes --find-links /wheels -r /requirements.txt && \
    python3 -m pip download --only-binary=:all: --no-deps --require-hashes --python-version 3.13 --abi cp313 \
    --platform manylinux_2_17_aarch64 --implementation cp -r /arm-wheel.txt -d wheels-arm
COPY workloads/mars-suite/kg7hf-110a-matrix/packet.py workloads/mars-suite/kg7hf-110a-matrix/reference.csv /work/intake/workloads/mars-suite/kg7hf-110a-matrix/
COPY workloads/mars-suite/kg7hf-110a-x86/signal-lab-spool.patch /work/intake/workloads/mars-suite/kg7hf-110a-x86/
COPY workloads/mars-suite/m110a-study/prepare.py workloads/mars-suite/m110a-study/pins.json workloads/mars-suite/m110a-study/compile.py workloads/mars-suite/m110a-study/arm_compile.py workloads/mars-suite/m110a-study/kg-clock.patch /work/intake/workloads/mars-suite/m110a-study/
RUN curl -fLsS --retry 3 https://github.com/user-attachments/files/36494390/110a-matrix-extension.zip -o /matrix.zip && \
    python3 -I "$STUDY/prepare.py" /matrix.zip
RUN --network=none python3 -I "$STUDY/compile.py" x86_64 && python3 -I "$STUDY/compile.py" arm64 && \
    python3 -I archive/110a-matrix-extension/reproduce/matrix.py plan --tools /work/build/x86_64/bin \
    --campaign /work/sources/modem-workspace/tests/campaign \
    --design /work/archive/110a-matrix-extension/reproduce/base-cases.csv --out /work/design

FROM toolchain AS package
RUN --network=none --mount=type=bind,source=workloads/mars-suite,target=/work/intake/workloads/mars-suite \
    python3 -I "$STUDY/public_jobs.py" /out

FROM scratch
COPY --from=package /out/ /
