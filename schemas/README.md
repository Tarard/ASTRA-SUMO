# ASTRA Schemas

`product/` holds the JSON Schemas of the request and data files that ASTRA commands read:

- `astra.network-facts.v1.schema.json`: dated road facts for `astra network calibrate`
- `astra.network-edit-ledger.v1.schema.json`: the ledger of `astra network verify-edit`
- `astra.network-aerial-review-request.v1.schema.json`: the request of `astra review render`
- `astra.motion-review-request.v1.schema.json`: the request of `astra review motion`
- `astra.site-parameters.v1.schema.json`: packaged site parameters

A schema version is not rewritten. A changed contract gets a new version.
