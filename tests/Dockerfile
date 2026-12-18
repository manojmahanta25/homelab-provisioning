FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash curl jq shellcheck \
 && pip install --no-cache-dir pytest pykickstart
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/src/server
WORKDIR /src
CMD ["pytest", "-q", "-p", "no:cacheprovider"]
