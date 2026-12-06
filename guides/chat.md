# Reports, pictures and links in the person's Chat

When someone needs to study a report, compare options or see what changed, present it as a responsive HTML page
in the project by default. Keep a short update in Chat and honor any format the person requests. Lead with the
finding or decision. For a visual comparison, put each picture beside its explanation and stack the labeled
before and after views on a phone. Open the board link at phone width and check that the pictures, text and
controls work without horizontal scrolling. For a version review with `colony progress --ready`, keep the
findings, styles and pictures in one HTML file that reads with scripts off, so the reviewed version travels together.

Give the report a stable project path and link it by title in Chat. Show it in Showcase when it is ready for
review (`colony show "Title" --what "What to compare" --link PATH`). Pin that same file in the project Library
when it will be consulted again (`colony pin PATH --title "Title"`). Use the project's own grouping and update
the same report when the findings change.

In the person's Chat, a picture in the project shows in your reply written `![what it shows](path)`, and a linked
file there (a PDF) opens; one made elsewhere is copied into the project first, and the copy linked. Link a project to
`/?n=NAME`, with its folder name URL-encoded (spaces as `%20`), so the link keeps its project as others are added.

A Codex file link such as `[the report](/home/me/project/docs/notes.md:42)` opens the existing file in the reader.
To land at a Markdown section, use its heading anchor, as in
`[the second part](docs/notes.md#the-second-part)` for the heading `## The second part`. Open the link in Chat
to check it before relying on it.
