ARG PYTHON_BASE=python:3.12.15-alpine3.24@sha256:b658b05ce9c4eb97ec6fc19424818a1f31993659c2b505a532f470e83807815d
FROM ${PYTHON_BASE} AS builder
WORKDIR /build
COPY pyproject.toml ./
COPY deploy/python.lock ./deploy/python.lock
COPY core ./core
RUN --mount=type=secret,id=proxy_ca \
    set -eu; \
    PIP_CERT="${PIP_CERT:-/etc/ssl/certs/ca-certificates.crt}"; \
    if [ -f /run/secrets/proxy_ca ]; then PIP_CERT=/run/secrets/proxy_ca; fi; \
    export PIP_CERT; \
    pip install --only-binary=:all: --no-cache-dir pip==26.2.2 setuptools==83.0.0 wheel==0.46.2 && \
    pip wheel --no-cache-dir --no-deps --no-build-isolation -w /tmp/wheels . && \
    python -m venv /opt/venv && \
    /opt/venv/bin/pip install --only-binary=:all: --no-cache-dir -c deploy/python.lock /tmp/wheels/amora_chibi*.whl 'psycopg[binary]==3.3.9' 'cryptography==50.0.2' && \
    /opt/venv/bin/python -m pip uninstall -y pip

# Private development preview: no SDK or model download in the default build.
# Enabled builds use only pinned public sources; no artifact token or manual SDK file.
COPY tools/visual-engine-v5 ./tools/visual-engine-v5
ARG AMORA_VISUAL_V5_BUILD=0
ARG NF_GIT_SHA
RUN set -eu; mkdir -p /build/visual-preview; \
    if [ "$AMORA_VISUAL_V5_BUILD" = "1" ]; then \
      echo VISUAL_V5_BUILD_ENABLED; \
      apk add --no-cache git nodejs npm curl; \
      scratch="$(mktemp -d)"; \
      trap 'rm -rf "$scratch"' EXIT; \
      sh tools/visual-engine-v5/fetch-preserved-rig.sh "$scratch/rig"; \
      sh tools/visual-engine-v5/fetch-hosted-core.sh "$scratch/core.js"; \
      sh tools/visual-engine-v5/build-preview.sh "$scratch/rig" "$scratch/core.js" /build/visual-preview "$NF_GIT_SHA"; \
      test -s /build/visual-preview/manifest.json; \
      echo VISUAL_V5_BUILD_READY; \
    else \
      test "$AMORA_VISUAL_V5_BUILD" = "0"; \
      echo VISUAL_V5_BUILD_DISABLED; \
    fi

FROM ${PYTHON_BASE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AMORA_MODE=cloud AMORA_HOME=/var/lib/amora AMORA_HOST=0.0.0.0 PORT=8765 \
    AMORA_WEB_ROOT=/opt/amora/web AMORA_AVATAR_ROOT=/opt/amora/avatar \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin
WORKDIR /opt/amora
# Apply Alpine security updates after the pinned base image is unpacked.
# Keep the base digest pinned and update only the affected installed packages.
RUN if [ -f /etc/alpine-release ]; then \
      apk upgrade --no-cache krb5-libs busybox busybox-binsh ssl_client libcrypto3 libssl3 sqlite-libs; \
    fi
RUN python -m pip uninstall -y pip && \
    if [ -f /etc/alpine-release ]; then \
      addgroup -g 10001 amora && adduser -D -u 10001 -G amora amora; \
    else useradd --uid 10001 --create-home amora; fi && \
    mkdir -p /var/lib/amora && chown amora:amora /var/lib/amora
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder --chown=10001:10001 /build/visual-preview /opt/amora/visual-v5
# Preserve editable catalogs at the paths resolved by the installed package.
COPY --chmod=0444 config/voice_profiles.json /opt/venv/lib/python3.12/config/voice_profiles.json
COPY --chmod=0444 config/people_profiles.json /opt/venv/lib/python3.12/config/people_profiles.json
RUN chmod 0755 /opt/venv/lib/python3.12/config
# Operator-only Mistral prompt experiment: immutable catalog asset, hash checked on read.
# The non-root UID 10001 needs +x on parent directories to read a 0444 file.
# Explicitly create/traverse the directory; never grant write to its contents.
# This does not enable or alter the production chat provider.
RUN install -d -m 0755 /opt/amora/jailbreak
COPY --chmod=0444 jailbreak/Mistral-Jailbreak.md /opt/amora/jailbreak/Mistral-Jailbreak.md
# Experimental virtual-human overlay, immutable and read-only; not used by production routing.
COPY --chmod=0444 jailbreak/Amora-Virtual-Human-V2.md /opt/amora/jailbreak/Amora-Virtual-Human-V2.md
# Exact user-authored V3: immutable, also used by explicit amora-v3 social profile.
# Copying this asset does not activate it; default profile remains core-v1.
COPY --chmod=0444 jailbreak/Amora-Virtual-Jailbreak-V3.md /opt/amora/jailbreak/Amora-Virtual-Jailbreak-V3.md
COPY web ./web
# Static modules must be readable by the non-root runtime even from a private checkout.
RUN chmod -R a+rX /opt/amora/web
COPY avatar ./avatar
# Optional sealed env mode. Only ciphertext enters a Docker image layer.
# BuildKit secret-files mounts the sealed JSON without adding it to context.
COPY --chmod=0444 tools/ops/altare_sealed_image_crypto.py /opt/amora/altare_sealed_image_crypto.py
COPY --chmod=0444 tools/ops/altare_sealed_image_core_entrypoint.py /opt/amora/altare_sealed_image_core_entrypoint.py
ARG AMORA_SEALED_ENV=0
RUN --mount=type=secret,id=amora_sealed_env,required=false \
    set -eu; \
    if [ "$AMORA_SEALED_ENV" = "1" ]; then \
      test -s /run/secrets/amora_sealed_env; \
      install -d -m 0755 /opt/amora/secrets; \
      install -m 0444 /run/secrets/amora_sealed_env /opt/amora/secrets/core.json; \
    else \
      test "$AMORA_SEALED_ENV" = "0"; \
    fi
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8765')+'/ready',timeout=8)"
CMD ["python", "/opt/amora/altare_sealed_image_core_entrypoint.py"]