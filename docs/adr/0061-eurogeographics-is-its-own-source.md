# 0061: EuroGeographics is its own source

## Status

Accepted.

## Context

The `gov` source held one layer per location: the agency config's layer
where one existed, else EuroGeographics (EuroRegionalMap or EuroGlobalMap).
A config for a European location therefore replaced the EuroGeographics
data, both in Compare sources and in the global build, which reads the
`gov` layer for a `gov` pick. Every `gov` pick was a EuroGeographics
location. Estonia's Land Board EHAK config showed the conflict: the global
build had to keep EuroGeographics for Estonia while the explorer showed the
EHAK layer.

A per-location override list in the global build would have kept one `gov`
slot, but the pick would name `gov` while the build read other data, and
`source_metadata` would describe the EHAK config for a build made from
EuroGeographics.

## Decision

`eurogeographics` is a boundary source of its own, built per location like
`gov` with the same level dissolve (`explorer/gov.py` `located(source)`),
published as `explorer/eurogeographics/eurogeographics_adm1..4` and shown in
Compare sources as "EuroGeographics". `gov` holds only agency configs. Picks
of EuroGeographics data name `eurogeographics` in the Google Sheet.

## Consequences

- A gov config for a European location adds a Government layer and leaves
  an `eurogeographics` pick unchanged.
- `source_metadata` has an `eurogeographics` row per location, with
  `product`, `scale` and the EuroGeographics notice from `licences.csv`.
- The 41 locations whose pick moves from `gov` to `eurogeographics` rebuild
  once in the global build, since the pick is part of each location's
  fingerprint.
