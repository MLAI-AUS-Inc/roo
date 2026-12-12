FROM python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d
# COPY --chmod would also apply the file mode to a directory it creates,
# leaving /opt/roo without search permission for the runtime user.
RUN mkdir -p /opt/roo
COPY --chmod=0444 hermes/egress/proxy.py /opt/roo/proxy.py
USER 10000:10000
ENTRYPOINT ["python", "-I", "/opt/roo/proxy.py"]
