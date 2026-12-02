# IOP 0.18.0

An agent can now read saved research notes through HTTP MCP as well as stdio. `experiment_files` finds files by name and reads UTF-8 text in bounded pages; Python, TypeScript, HTTP and CLI expose the same behavior. Raw files and existing listing responses remain available.

Saved methods can be searched by name or description and paged. MCP lists 20 at a time; Python, TypeScript and HTTP retain their existing complete-list default. The `keep` prompt reads the submitted method without loading accumulated operation history. The laboratory resource uses the same brief overview as `lab_context`.

`operating_conditions(condition=..., maintain=true)` now maintains the named condition. Previously the singular selector was dropped from maintenance requests. Plural selections also work when reading condition states. MCP errors retain the service's condition, resource and maintenance details, so the next action can use the returned identifiers.

IOP Connect 1.12.0 follows the complete path from finding prior work to reading its conclusion and continuing the study. No new MCP tools or guide topics are added.
