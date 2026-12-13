# syntax=docker/dockerfile:1.7
# Headless SysML v2 validator built on the OMG Pilot Implementation.
# Upgrade: bump PILOT_TAG / KERNEL_VERSION / KERNEL_SHA256 together
# (digest from the GitHub release asset), then run `make model-validate`.

ARG PILOT_TAG=2026-10
ARG KERNEL_VERSION=0.64.0
ARG KERNEL_SHA256=f6d1a50d1446396c8a1c060d84a448fbb498f178ceea99d7e232a50354afa7ac

# --- fetch: download (checksum-verified) and unpack the kernel distribution ---
FROM busybox:1.37.0 AS fetch
ARG PILOT_TAG
ARG KERNEL_VERSION
ARG KERNEL_SHA256
ADD --checksum=sha256:${KERNEL_SHA256} \
    https://github.com/Systems-Modeling/SysML-v2-Pilot-Implementation/releases/download/${PILOT_TAG}/jupyter-sysml-kernel-${KERNEL_VERSION}.zip \
    /tmp/kernel.zip
RUN set -eu; \
    mkdir -p /tmp/k /opt/sysml; \
    unzip -q /tmp/kernel.zip -d /tmp/k; \
    jar="$(find /tmp/k -name 'jupyter-sysml-kernel-*-all.jar' | head -n1)"; \
    lib="$(find /tmp/k -type d -name 'sysml.library' | head -n1)"; \
    test -n "$jar" && test -n "$lib"; \
    cp "$jar" /opt/sysml/sysml.jar; \
    cp -r "$lib" /opt/sysml/sysml.library

# --- runtime: JRE + jar + standard library + wrapper, non-root ---
FROM eclipse-temurin:21.0.13.1_2-jre-noble@sha256:d8c4be3c3bfbb003cf84ce7ad32dd73533cee8f21bd8a0a1f9a38eaddcdfd443
ARG PILOT_TAG
ARG KERNEL_VERSION
LABEL org.opencontainers.image.title="passplan-sysml-validator" \
      org.opencontainers.image.description="Headless SysML v2 validation (OMG Pilot ${PILOT_TAG}, kernel ${KERNEL_VERSION})" \
      org.opencontainers.image.licenses="EPL-2.0"
COPY --from=fetch /opt/sysml /opt/sysml
COPY validate.sh /usr/local/bin/sysml-validate
RUN chmod 0755 /usr/local/bin/sysml-validate
USER 65532:65532
WORKDIR /model
ENTRYPOINT ["/usr/local/bin/sysml-validate"]
CMD ["/model"]
