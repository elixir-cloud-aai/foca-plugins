# Image of the hash step of `tes.cache.tasks`: Python and the hash step
# (`hashstep.py` of the plugin's package, standard library only) as
# `tes-cache-hash`. Build it with the plugin's directory as the build
# context (only the files of `.dockerignore`'s allowlist go into it), e.g.,
# from the repository root:
#
#   docker build -f plugins/tes/cache/tasks/image/Dockerfile \
#     -t tes-cache-hash plugins/tes/cache/tasks
#
# The release workflow publishes it with each release of the plugin, as
# `elixircloud/foca-plugin-tes-cache-tasks-hashstep:<version>`.

# Base image by digest (the same as the decryption image of
# `tes.data.crypt4gh`, so that nodes that run both pull its layers once)
FROM python:3.13-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

LABEL org.opencontainers.image.title="TES job cache hash step"
LABEL org.opencontainers.image.description="Hashes the inputs of TES tasks, as the first executor that the FOCA plugin tes.cache.tasks adds"
LABEL org.opencontainers.image.url="https://github.com/elixir-cloud-aai/foca-plugins/tree/dev/plugins/tes/cache/tasks"
LABEL org.opencontainers.image.source="https://github.com/elixir-cloud-aai/foca-plugins"
LABEL org.opencontainers.image.documentation="https://foca-plugins.readthedocs.io/"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.authors="ELIXIR On-Cloud <cloud-service@elixir-europe.org>"
LABEL org.opencontainers.image.vendor="ELIXIR On-Cloud"

# The Debian updates available at build time, which the pinned base image
# gets only once upstream rebuilds it (as in FOCA's image); then pip is
# removed, which the step doesn't need (it uses the standard library only),
# so that the vulnerabilities of pip and of the packages that it vendors
# aren't in the image
RUN apt-get update --error-on=any && \
    DEBIAN_FRONTEND=noninteractive \
        apt-get upgrade -y --with-new-pkgs --no-install-recommends \
            -o Dpkg::Options::=--force-confdef \
            -o Dpkg::Options::=--force-confold && \
    rm -rf /var/lib/apt/lists/* && \
    pip uninstall --yes pip

COPY --chmod=0755 src/foca_plugins/tes/cache/tasks/hashstep.py /usr/local/bin/tes-cache-hash

# Runs as a user without name or home, not as root: the step only reads the
# task's inputs, which TES services download readable for all; a file that
# it can't read gives `skip=unreadable`, and the user's command runs as
# usual. Any other user works too (e.g., OpenShift's random ones)
USER 65532:65532

# Isolated mode (`-I -S`), so that no environment variable (e.g.,
# `PYTHONPATH`) or file in the working directory changes what the step
# imports; reads the default request path
ENTRYPOINT []
CMD ["python3", "-I", "-S", "/usr/local/bin/tes-cache-hash"]
