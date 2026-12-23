# Contributing

## Development Guidelines

This project contains additional development guidance in [CLAUDE.md](CLAUDE.md).

Contributors should review CLAUDE.md before making architectural, parser, entity, repair or testing related changes.

CLAUDE.md contains project-specific information about:
- Home Assistant patterns
- Tibber Pulse architecture
- MQTT message handling
- DLMS/COSEM parsing
- Raw capture workflows
- Testing requirements

## Validating with hassfest

CI runs Home Assistant's hassfest on every push. To run it locally without Docker:

```
python scripts/run_hassfest.py
```

It checks the integration as a custom integration, and checks the rules in `quality_scale.yaml` for the tier the manifest declares, which hassfest skips for custom integrations. Use `--tier platinum` to check another tier. The first run downloads the parts of Home Assistant Core it needs into `.hassfest/` (ignored by git), which takes a few minutes.
