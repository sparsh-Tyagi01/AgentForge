# Workflow JSON schemas

`workflow-v1.schema.json` is the generated canonical workflow envelope. The API's exact type/version node registry owns config and port validation. See the [workflow compiler API](../../docs/api/workflow-compiler.md) for the catalog, typed compiler endpoint and examples.

Run `make contracts` from the repository root to regenerate. Schema v1 and compiler v1 are independently tagged. Future incompatible graph changes need a new workflow schema version.

The [node SDK v1 schema](node-sdk-v1.schema.json) describes the trusted runtime context and the completed, waiting and failed results.
