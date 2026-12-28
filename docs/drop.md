# A page to drop chats on

```sh
wadachi drop --store DIR                       # http://127.0.0.1:8460, for this machine
wadachi drop --store DIR --host drop.example   # behind a tunnel or HTTPS proxy with that name
wadachi drop --host drop.example --link 10     # a sign-in link: works once, within 10 minutes
```

Paste what a chat answered, or drop its export file. The page says how many
messages came through and which did not, and gives the command to go on in
another agent. It also has the [export prompt](../prompts/README.md#once) to copy.

- **What is kept:** the dropped bytes in `DIR/raw/<sha256>/`, before anything
  tries to read them, and also when nothing can. The converted sessions are in
  `DIR/sessions/`. When a later export of the same chat replaces one, the
  earlier record moves to `DIR/older/`. Nothing is deleted.
- **Signing in:** there is no password. A link signs in one device for 180 days.
  A device that is in can make a link for another. The links and sign-ins are
  random, and only their hashes are kept, in `~/.config/wadachi/drop.json`.
  Delete that file to sign everything out.
- **What it is not:** it is for one person. Everyone who is signed in sees the
  titles of everything dropped. It does not show the conversations' text.
- It listens on this machine only, and refuses any other address. It answers
  only to the name in `--host`, and takes changes only from its own page.
- One drop is at most 64 MB, and 256 MB unpacked.

On Windows it does not run: it uses file locks that are not there.
