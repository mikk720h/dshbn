# Test fixtures

- `odm/*.json` — official ContentHash test vectors from TheDiscDB's
  [optical-disc-manifest](https://github.com/TheDiscDb/optical-disc-manifest) repo (`tests/valid/`, Apache-2.0).
- `thediscdb/identify-*.json` — real responses of TheDiscDB's GraphQL API (Nov 2026) for the identify query
  in `discrip/thediscdb.py`.
- `thediscdb/alien-2013-blu-ray-disc01.json` — trimmed copy of
  `data/movie/Alien (1979)/2013-blu-ray/disc01.json` from [TheDiscDb/data](https://github.com/TheDiscDb/data) (MIT):
  all identified titles plus a few others, `Tracks` removed.
- `thediscdb/tree-sample.json` — a few paths from that repo's git tree.
- `makemkv-alien-1.18.4.txt` — trimmed `disc01.txt` (a real `makemkvcon -r --minlength=0 info` log from
  MakeMKV 1.18.4) from the same data repo: all TINFO lines, SINFO for titles 1 and 2.
- `makemkv-ernest-celestine.txt` — the owner's own disc (American Blu-ray, MakeMKV 2.1.0, drive names masked): an
  extra longer than the film, and the film in two angles.
- `makemkv-worlds-end.txt` — the owner's own disc (The World's End, Blu-ray, MakeMKV 2.1.0): a film with four extras
  of 21-27 minutes and Universal's code in its name. Only the titles, SINFO for titles 0-6.
