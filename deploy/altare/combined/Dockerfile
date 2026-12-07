# Build this release from the unsealed Core + Discord images from the same
# reviewed commit. The packaging workflow builds both inputs locally first.
ARG CORE_IMAGE=amora-core:bundle-input
ARG DISCORD_IMAGE=amora-discord:bundle-input
FROM ${DISCORD_IMAGE} AS discord_source
FROM ${CORE_IMAGE} AS combined
USER 0
RUN test ! -e /opt/amora/secrets/core.json && \
    apk add --no-cache libstdc++ vips-tools ffmpeg tini
COPY --from=discord_source /usr/local/bin/node /usr/local/bin/node
COPY --from=discord_source --chown=0:0 /opt/amora/workers /opt/amora/workers
COPY --chmod=0555 deploy/altare/combined/supervisor.py /opt/amora/altare_combined_supervisor.py
ARG AMORA_BUILD_SHA
ENV NODE_ENV=production AMORA_BUILD_SHA=${AMORA_BUILD_SHA} \
    AMORA_BUNDLE_MODE=staging PORT=""
USER 10001:10001
RUN node --version && command -v ffmpeg && command -v vipsthumbnail
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s \
  CMD ["python", "/opt/amora/altare_combined_supervisor.py", "--probe"]
ENTRYPOINT ["/sbin/tini", "-s", "--"]
CMD ["python", "/opt/amora/altare_combined_supervisor.py"]
