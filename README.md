# astrbot-p-image

Generate images through a compatible text-to-image API.

## Features

- Supports model list retrieval and numbered model selection.
- Supports multi-key failover for text-to-image generation.

## Installation

1. Clone or download this repository.
2. Copy the `p_image` directory into your AstrBot plugin directory.
3. Open the AstrBot plugin configuration page and fill in the required settings.
4. Restart AstrBot or reload the plugin.

## Usage

- Main command: `/p画图`
- Detailed command examples: see `p_image/README.md`

## Repository Structure

- `p_image/main.py`
- `p_image/_conf_schema.json`
- `p_image/metadata.yaml`
- `p_image/README.md`

## Notes

- Sensitive local API endpoints and keys have been replaced with placeholders where applicable.
- Runtime-specific local config files are not included.
