# Gold policy templates

`provisional/` holds a SMALL provisional set written by the authors so that RQ1-RQ4 can run on
the pilot before M17 (TempACP-Bench, >= 80 templates, gold written by two annotators) exists.
Every file there has `provisional: true`. Results that use them are pilot results only;
the confirmatory runs use the M17 test templates (replace the folder, rerun `workloads build`).

Fields: id, family, split (train | dev | test), provisional, card, attributes_needed, cedar
(inline) or gold (path relative to this folder).
