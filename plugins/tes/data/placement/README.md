# tes.data.placement

<!-- --8<-- [start:summary] -->
TODO: what the plugin does, in a few sentences.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.data.placement` |
| Distribution | `foca-plugin-tes-data-placement` |
| Import path | `foca_plugins.tes.data.placement` |
| APIs | TODO |
| Phases | TODO |
| Maturity | experimental |
| Data transfers | TODO: third parties that get request data, or none |
| FOCA | TODO |

## What it does

TODO: per phase, what the plugin changes, records (annotations), and when
it raises `NotApplicable`, `Rejected` or fails.

## Configuration

```yaml
plugins:
  available:
    tes.data.placement:
      distribution: foca-plugin-tes-data-placement
      config: {}  # TODO
  pipeline:
    - id: TODO
      alternatives:
        - plugin: tes.data.placement
          params: {}  # TODO
```

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| TODO | | | |

## Installation

```bash
pip install foca-plugin-tes-data-placement
```

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
