# syntax=docker/dockerfile:1
# Candidate executables and the two public overlay ZIPs. NOT YET RUN: the candidate has no pin.
#
#   docker build --platform linux/amd64 -f workloads/mars-suite/m110a-study/Dockerfile \
#     --target toolchain -t m110a-study-tools .
#   docker build --platform linux/amd64 -f workloads/mars-suite/m110a-upgrade/Dockerfile \
#     --build-context study=DIR_WITH_THE_TWO_REGISTERED_STUDY_ZIPS --output type=local,dest=OUT .
#
# The first image is the finished study's toolchain stage (GCC 14.2, the cross compiler, the
# hashed wheels). Only the candidate's source is fetched here; the compile and the packaging
# have no network.
FROM m110a-study-tools AS candidate
ENV UP=/work/intake/workloads/mars-suite/m110a-upgrade
COPY workloads/mars-suite/m110a-study/ /work/intake/workloads/mars-suite/m110a-study/
COPY workloads/mars-suite/m110a-upgrade/ /work/intake/workloads/mars-suite/m110a-upgrade/
RUN python3 -I "$UP/up_package.py" fetch
RUN --network=none python3 -I "$UP/up_package.py" compile x86_64 && python3 -I "$UP/up_package.py" compile arm64

FROM candidate AS package
RUN --network=none --mount=type=bind,source=workloads/mars-suite,target=/work/intake/workloads/mars-suite \
    --mount=type=bind,from=study,target=/study \
    python3 -I "$UP/up_package.py" build /out --study-zips /study

FROM scratch
COPY --from=package /out/ /
