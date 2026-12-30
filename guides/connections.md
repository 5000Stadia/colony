# Outside services

Connectors (the person's Gmail, Drive, Chrome, plugins' servers) are off here until switched on: `colony connect --list`
shows what exists; `colony connect --on NAME` switches one on.

Outside services (an API, a mailbox) reach you as connections, set once for the colony and shared, tuned per project.
Whatever needs an account or a key, or sends, posts or spends, goes through one, even for this project alone (it can
have its own account there), never wired into the project with its keys in a file; public data needing neither, your
own code may fetch. One the work needs and you lack, or one another project uses that you can't switch on: ask colony
(`colony send colony --ask "the service, and what the work needs from it"`). Colony sets it up and the person approves
it; they enter its keys on the board, never in a chat.

A password or key the person typed into Chat anyway: never tell them it wasn't saved. Your program's own record of the
conversation keeps it, and so may colony's backup; `.board/said.jsonl` and `messages.jsonl` leave out only a known kind of
key, or a password right beside its login. Say so, and suggest changing it once the work is done.
