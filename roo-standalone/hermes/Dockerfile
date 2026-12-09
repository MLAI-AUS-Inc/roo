# Registry manifest inspected 2026-12-09; upstream release 1.0.0, source
# 2e0157dd930767521e3f9ed1a7f61a7b59a0576d. A digest pins both platform images.
FROM nousresearch/hermes-agent:v1.0.0@sha256:0e964bd756f03328d591d12e5457259fdc494f014defc800dfe36798f9d392a8

USER root
RUN mkdir -p /state /workspace /opt/roo-hermes \
    && chown 10000:10000 /state /workspace
COPY --chmod=0555 hermes/entrypoint.sh /opt/roo-hermes/entrypoint.sh
COPY --chmod=0444 hermes/acp_entry.py /opt/roo-hermes/acp_entry.py
ENV HOME=/state HERMES_HOME=/state HERMES_WRITE_SAFE_ROOT=/workspace \
    HERMES_DISABLE_LAZY_INSTALLS=1 \
    PYTHONNOUSERSITE=1 PYTHONUNBUFFERED=1 XDG_CACHE_HOME=/tmp/hermes-cache \
    XDG_RUNTIME_DIR=/tmp/hermes-runtime
USER 10000:10000
WORKDIR /workspace
# The launcher supplies --init, a read-only root, task-only mounts and an internal
# network. Browser tools are opt-in per task; the base includes headless Chromium.
ENTRYPOINT ["/opt/roo-hermes/entrypoint.sh"]
CMD []
