# fix-pack

This branch is generated from `main` by the "Publish fix pack" workflow
and must not be edited by hand. It holds one `v<version>/fix_pack.json`
per schema version, which ProtonShift downloads to pick up new Diagnose
rules. To change a rule, change `protonshift/core/data/fix_pack.json` on
`main` by pull request. The format is described in
[docs/fix-pack.md](https://github.com/I4cTime/protonshift/blob/main/docs/fix-pack.md).
