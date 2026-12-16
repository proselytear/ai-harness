FROM maven:3.9.11-eclipse-temurin-21@sha256:6fdc855a6ed81d288ca7ca37ac6ff5e9308b612485c0801d70b25a858c83d237 AS base

# Only the locked, unmodified application can resolve dependencies online.
FROM base AS warm
WORKDIR /base
COPY app/pom.xml app/openapi.yaml ./
COPY app/src/ src/
RUN mvn -B -ntp -Dmaven.repo.local=/repo verify || \
    (sleep 3 && mvn -B -ntp -Dmaven.repo.local=/repo -U verify)

FROM base
COPY --from=warm /repo /repo
COPY app/pom.xml /opt/base/pom.xml
COPY build.sh /opt/base/build.sh
USER 10001:10001
ENV HOME=/tmp MAVEN_CONFIG=/tmp/.m2
WORKDIR /tmp
# The runner normally removes the container. Bound its lifetime even on SIGKILL.
ENTRYPOINT ["sleep", "600"]
