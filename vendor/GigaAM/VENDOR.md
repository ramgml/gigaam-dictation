# Vendored GigaAM

- Upstream: https://github.com/salute-developers/GigaAM
- Commit: `e9bbf2e` (`e9bbf2e773eedd217c6f0d3b89b9728c41332b7d`)
- Vendored: 2026-12-01
- License: MIT (see `LICENSE` in this directory)

## Local changes

- `gigaam/streaming.py`: added `GigaAMStreaming.current_text()`, which decodes every
  token accumulated so far, including the trailing unstable word, for the live
  dictation preview.

No other local changes. The upstream git metadata was moved outside this repository
to `/home/aero/apps/gigaam-dictation-vendor-GigaAM.git` so upstream updates remain
possible:

```bash
git --git-dir=/home/aero/apps/gigaam-dictation-vendor-GigaAM.git \
    --work-tree=/home/aero/apps/gigaam-dictation/vendor/GigaAM status
```
