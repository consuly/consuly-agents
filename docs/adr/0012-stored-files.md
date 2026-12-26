# 0012: Files that agents pass on are records

Status: accepted, 2026-12-25

## Context

Each use of `code` starts in an empty VM ([0011](0011-sandbox.md)). An agent had to send every file again with each use, and
other agents only saw the output. Agents collaborate only through stored records, so files must become records too.

## Decision

**Each use leaves its files behind.** After the command, also if it failed, the sandbox returns the text files in the working
folder. They become one record that belongs to the tool use. It is never changed: a later use stores its own.

**A use can start from earlier ones.** `start_from` names up to five uses, and their files are written before those that the agent
sends. They must belong to the same objective. Prompts show only the names of files, under the identifier of the use.

**Approval still covers exactly what runs.** A request holds the identifiers, and the records behind them cannot change.
`GET /api/objectives/{id}/files/{call_id}` shows the files.

**In PostgreSQL**, not in a separate store. A record and its event are then saved together, and there is nothing more to run or
back up. The event `files.stored` holds the SHA-256 and the number of files, never a name or text.

**Limits:** 200 files and 1 MB for each use, only valid UTF-8 text. `.git`, caches, links and `node_modules` are left out. Known
secrets are removed from the text.

## Consequences

- Files are untrusted, like the output they come with. They only ever run in a VM.
- Images and other binary files cannot be passed on. The pictures of `screenshot` are stored apart: see [0014](0014-screenshots.md).
- A use stores all its files again, also those that did not change. That is simple, and costs at most 1 MB for each use.
- Only workers with `code` can read the files. The reviewer sees their names, so results must still be reported in text.
- File modes are not kept: a script needs `bash script.sh`.
