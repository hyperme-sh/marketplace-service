FROM python:3.13-slim-bookworm AS install
COPY wheels /wheels
RUN --network=none python -m pip install --only-binary=:all: --no-index --no-deps --no-cache-dir --prefix=/runtime /wheels/*.whl
RUN rm -rf /runtime/share/jupyter
FROM python:3.13-slim-bookworm AS notices
COPY --from=install /runtime /usr/local
COPY notice-tools /notice-tools
RUN --network=none python /notice-tools/prepare_notices.py /third-party /notice-tools/supplements
FROM python:3.13-slim-bookworm
COPY --from=install /runtime /usr/local
COPY LICENSE NOTICE /usr/share/doc/marketplace-service/
COPY --from=notices /third-party /usr/share/doc/marketplace-service/third-party
ARG SOURCE_SHA
LABEL org.opencontainers.image.source="https://github.com/hyperme-sh/marketplace-service" \
      org.opencontainers.image.revision="${SOURCE_SHA}"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65532:65532
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "marketplace_service.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
