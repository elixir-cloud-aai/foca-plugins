# Gateway images

There is no published image per combination of plugins. As the operator of a
gateway app (for example, proTES), you build your own: an image derived from
the app's release image, with exactly the plugins that you choose. This page
says how to build one that is pinned, scanned and signed, and how to verify
and upgrade it.

| Property | How |
| --- | --- |
| Pinned | the base image by digest; each plugin, and each dependency that the base image lacks, by exact version and hash |
| Verified | the signature of the base image and the build provenance of the wheels are checked before the build |
| Closed | the build installs the files that you downloaded and verified, without a package index |
| Scanned | the pushed digest is scanned for known vulnerabilities before it is signed and tagged |
| Signed | the digest that was scanned is signed; deployments use that digest |

!!! warning "Plugins are fully trusted code"

    Plugins run in the processes of the gateway, with its credentials.
    Hashes and signatures show that a plugin is the one that its project
    published, not that it is harmless: install only plugins that you have
    reviewed and trust.

## What release images contain

A release image of a gateway app has the plugins that its default
configuration uses, and may have some more, chosen by the app's project. It
isn't meant to have all plugins: every plugin adds code, dependencies and
scanner findings to all deployments. Add every other plugin yourself, as
described below, even if it is part of a [release
train](installing.md#release-trains-the-meta-distribution).

For example, the image of proTES 0.11.0 has `generic.routing.random`, which
its default pipeline uses, and `tes.routing.distance`, `generic.routing.carbon`,
`tes.routing.carbon` and `tes.data.placement`, which you must enable; it
doesn't have `tes.data.crypt4gh`. [Step 1](#1-pin-the-base-image) shows
how to list the plugins of an image.

## Before you start

You need Docker with Buildx, the [GitHub CLI](https://cli.github.com/)
(`gh`), [cosign](https://docs.sigstore.dev/cosign/) 3 or later,
[Trivy](https://trivy.dev/), Git, jq, and a registry that you can push to.

The recipe uses the files of proTES' [example for plugin
images](https://github.com/elixir-cloud-aai/proTES/tree/v0.11.0/examples/plugin-image):
a `Dockerfile` and the scripts `resolve.sh` and `download.sh`. Copy them, from
the release that you build on, into a directory of your own, and keep that
directory in version control:

```bash
git clone --depth 1 --branch v0.11.0 https://github.com/elixir-cloud-aai/proTES.git
git -C proTES rev-parse HEAD  # must print 016d89db246b67f2830951cc9b8d18cd434e5eb9
cp -r proTES/examples/plugin-image gateway-image
cd gateway-image
```

The scripts and the `Dockerfile` run with your rights, so check that the
commit is the one of the release (for other releases, the release page on
GitHub shows it), and review the files before you use them.

Run all further commands in this directory, in the same shell. They use
these variables; replace the registry with yours:

```bash
export IMAGE=registry.example.org/protes-plugins  # your image, without a tag
export VERSION=0.11.0-1  # its version: that of the base image, and a build number
```

??? note "Other gateway apps"

    The files work with release images of other gateway apps if these are
    built on a FOCA image, too: pass their image as `PROTES_IMAGE`, and set
    the last `USER` of the `Dockerfile` to the user that the app's image
    runs as. This is untested: proTES is the only gateway app with released
    plugin support so far.

## 1. Pin the base image

Look up the digest of the release image, and put it into the reference:

```bash
docker buildx imagetools inspect docker.io/elixircloud/protes:0.11.0 \
  --format '{{ json .Manifest }}' | jq -r .digest
export BASE_IMAGE=docker.io/elixircloud/protes:0.11.0@sha256:<digest>
```

Check that the app's release workflow built and signed it:

```bash
cosign verify "$BASE_IMAGE" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/elixir-cloud-aai/protes/.github/workflows/release.yml@refs/tags/v0.11.0
```

Only then run it, for example, to list its plugins (FOCA's own, `foca.*`, are
always there and aren't listed):

```bash
docker run --rm --entrypoint python "$BASE_IMAGE" -c '
from importlib.metadata import entry_points
for plugin in entry_points(group="foca.plugins"):
    print(plugin.name, plugin.dist.name, plugin.dist.version)'
```

## 2. Pin the plugins

List the plugins that you want in `plugins.in`, for example:

```text
foca-plugin-tes-data-crypt4gh==0.2.1
```

Then resolve them against the base image:

```bash
./resolve.sh "$BASE_IMAGE" plugins.in plugins.txt
```

`plugins.txt` now has the distributions that the base image lacks, with
their versions and hashes. Review it: it is the complete list of what your
image adds. Commit `plugins.in` and `plugins.txt`.

The packages of the base image are never changed. If a plugin needs another
version of one of them, `resolve.sh` fails. Usually this is FOCA, as each
plugin release supports certain FOCA minor versions only: for example,
`foca-plugin-tes-cache-tasks` 0.1.0 needs FOCA 0.25, but the image of
proTES 0.11.0 has FOCA 0.24. Choose an older release of the plugin, or a newer one
of the app. To find the newest release that fits, leave out the version in
`plugins.in`, then pin the version that `resolve.sh` found.

## 3. Download and verify the plugins

```bash
./download.sh "$BASE_IMAGE" plugins.txt wheels
```

The hashes of `plugins.txt` ensure that you build with the files that you
resolved, not that these came from the plugin's project. So check the build
provenance of each wheel, for example, of a plugin of this repository:

```bash
gh attestation verify wheels/foca_plugin_tes_data_crypt4gh-0.2.1-py3-none-any.whl \
  --repo elixir-cloud-aai/foca-plugins \
  --signer-workflow elixir-cloud-aai/foca-plugins/.github/workflows/release.yml \
  --source-ref refs/tags/foca-plugin-tes-data-crypt4gh-v0.2.1
```

Check wheels of other projects as these document.

Some plugins also have an image that runs at the backends (for example, the
decryption image of `tes.data.crypt4gh`). It isn't part of the gateway image:
pin it by digest in the plugin's configuration (see the plugin's README).

## 4. Build and push

Create a builder, once (Docker's default builder may not support SBOM and
provenance):

```bash
docker buildx create --name gateway-image --driver docker-container
```

Build the image with an SBOM and build provenance, and push it by digest,
without a tag, so that nobody deploys it by its version before it is scanned:

```bash
rm -f metadata.json  # of an earlier build
docker buildx build --builder gateway-image \
  --build-arg PROTES_IMAGE="$BASE_IMAGE" \
  --sbom=true --provenance=mode=max \
  --output "type=image,name=$IMAGE,push-by-digest=true,name-canonical=true,push=true" \
  --metadata-file metadata.json . \
  && export DIGEST="$(jq -r '."containerimage.digest"' metadata.json)" \
  || unset DIGEST
```

The build installs only the wheels in `wheels/`, never from a package index,
and fails if the hash of a wheel differs from `plugins.txt` or a dependency
is missing. Then `DIGEST` isn't set: fix the build before you go on.

If a plugin needs a data file (for example, the GeoIP database of
`tes.routing.distance`), put the file into the directory, let it into the
build with a line `!<file>` in `Dockerfile.dockerignore`, and add
`COPY <file> <path in the image>` at the end of the `Dockerfile`. Record the
file's SHA-256 hash, and compare it before each build.

## 5. Scan

Scan the digest that you pushed, and stop if the scan fails:

```bash
trivy image --image-src remote --severity HIGH,CRITICAL --ignore-unfixed \
  --exit-code 1 "$IMAGE@$DIGEST"
```

This is the rule for the release images of ELIXIR On-Cloud: no critical or high
vulnerabilities that have a fix. Expect findings nevertheless: the base image
was clean when it was released, but new vulnerabilities become known all the
time. To see where a finding comes from, scan `$BASE_IMAGE` too:

- Only in your image: it comes from a plugin or its dependencies. Choose
  another version, and start again with step 2.
- Also in the base image: move to a newer release of the app that fixes it.
  If there is none, assess whether the finding affects your deployment. If
  you accept it, record why, and until when, in a file `.trivyignore.yaml`,
  and pass it to the scan with `--ignorefile .trivyignore.yaml`:

    ```yaml
    vulnerabilities:
      - id: CVE-<year>-<number>
        statement: <why it doesn't affect your deployment>
        expired_at: <YYYY-MM-DD>
    ```

Scan the image that you run regularly, not only when you build it.

## 6. Sign and tag

Sign the digest, not a tag. With a key pair of your own (create it once with
`cosign generate-key-pair`; keep `cosign.key` and its password secret and
out of the repository):

```bash
cosign signing-config create --out signing-config.json
cosign sign --key cosign.key --signing-config signing-config.json "$IMAGE@$DIGEST"
```

The empty signing configuration keeps the signature out of public services.
Without it, cosign records the signature in Sigstore's public transparency
log, where the record can't be deleted.

If you build in a CI service whose identity Sigstore accepts (for example,
GitHub Actions), you can sign without a key instead, as the release
workflows of proTES and of this repository do: `cosign sign --yes "$IMAGE@$DIGEST"`, in a job with the
permission `id-token: write`. The signature then names your workflow, and is
always recorded in the public log.

Only now, tag the digest:

```bash
docker buildx imagetools create --prefer-index=false --tag "$IMAGE:$VERSION" "$IMAGE@$DIGEST"
```

Never move a version tag to another digest: a rebuild gets the next build
number.

## 7. Verify and deploy

Before each deployment, verify the signature of the digest. With a key pair:

```bash
cosign verify --key cosign.pub --insecure-ignore-tlog=true "$IMAGE@$DIGEST"
```

`--insecure-ignore-tlog=true` is needed because the signature isn't in the
transparency log: you trust the key alone, so replace it if it may have
leaked. For signatures of a CI workflow, verify its identity instead:

```bash
cosign verify "$IMAGE@$DIGEST" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/<owner>/<repository>/.github/workflows/<workflow>.yml@<ref>
```

A cluster can enforce this check with an admission controller that verifies
cosign signatures.

To see what the image was built from (the provenance names the base image
with its digest) and what it contains:

```bash
docker buildx imagetools inspect "$IMAGE@$DIGEST" --format '{{ json .Provenance }}'
docker buildx imagetools inspect "$IMAGE@$DIGEST" --format '{{ json .SBOM }}'
```

Deploy the image by digest, and enable the plugins in the app's
configuration: installed is not enabled. For proTES, see
[Deploying](https://protes.readthedocs.io/en/latest/plugin-images/#deploying)
in its documentation. The app refuses to start if an enabled plugin isn't
installed, so an image without the plugin fails at once, not with the first
job.

## Upgrading

Images don't update themselves. Rebuild yours when the app, a plugin or a
dependency has a release that you need, at the latest when the scan of the
running image finds a vulnerability with a fix:

1. Read the release notes of the app and the changelogs of the plugins.
2. Export the variables again, with a new `VERSION`: the next build number,
   or the version of a new release of the app. For a new release, also copy the
   files of its example again (keep your own changes), and repeat step 1 for
   its image.
3. Update the versions in `plugins.in`, and repeat steps 2 and 3, even if
   you only changed the base image: its packages have changed, and it may
   now contain a plugin that you added before (`plugins.txt` then no longer
   lists it). Empty the directory `wheels` first.
4. Review the changes of `plugins.txt` in version control. If it is empty, the
   release image has all your plugins: deploy it directly.
5. Repeat steps 4 to 7, and try the image in a test deployment before you
   replace the one in production.

To roll back, deploy the previous digest again. Keep the images that you may
roll back to, with their signatures, in the registry.

## What is tested

We ran steps 1 to 7 on 2026-12-29, on `linux/amd64`, with
proTES 0.11.0 and `foca-plugin-tes-data-crypt4gh` 0.2.1, against a local
registry, signing with a key pair. The scan found no vulnerabilities in the
image or its base image. The gateway started with the plugin enabled, and the
release image without the plugin refused to start. proTES' CI also tests the
`Dockerfile` and the scripts, with a test plugin.

Not tested: signing your image without a key in a CI service, enforcing
signatures in a cluster, upgrading or rolling back a running deployment, images for other platforms, and other gateway apps.
