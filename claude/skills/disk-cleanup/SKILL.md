---
name: disk-cleanup
description: Audit disk usage on a Mac or clear selected development and browser caches. Use when disk space is low, for a storage report, or to repeat cleanup A–F. Always keep Ardia's cache.
---

# Mac disk cleanup

Use the current Mac unless the user names a different one. Check its name with `scutil --get ComputerName`.
Stop if the name differs from the requested Mac.
Use the current user's account. Run the commands from this skill's directory.

## Choose a mode

- **No arguments or audit.** Run the read-only audit below. Show the largest items and wait for a selection.
- **Preview.** Run `python3 -B scripts/cleanup.py` to estimate the six cache groups only.
- **Clean.** Accept an explicit selection in the current request or a reply to the audit.
  For `clean A-F`, run `python3 -B scripts/cleanup.py --apply A-F`.
  For `clean ACE`, run `python3 -B scripts/cleanup.py --apply ACE`.
  Use only the selected letters. Skip the full audit for an explicit cleanup request.

A previous run gives no permission to delete files. If the selection is unclear, preview and ask.
If the helper cannot honor an exclusion, skip the affected group and tell the user.
Never expand the selection to compensate for a small result.

| Group | Clear                                                          | Keep                                           |
| ----- | -------------------------------------------------------------- | ---------------------------------------------- |
| A     | Idle Blender GPU and Metal caches                              | Projects, backups and open caches              |
| B     | Local Colima Docker build cache and unused disk blocks         | Images, containers, volumes and other contexts |
| C     | pnpm cache in `~/Library/Caches/pnpm`                          | Both shared pnpm stores                        |
| D     | npm, Bun, Gradle, Homebrew and pip caches                      | Installed tools and Homebrew backups           |
| E     | Chrome, Chrome for Testing, Arc, Brave, Firefox and Dia caches | Ardia, browser profiles, cookies and passwords |
| F     | Simulator shared library caches                                | Runtimes, devices and their data               |

Leave busy caches alone. Do not quit apps or start Docker. Never replace a failed operation with a broader cleanup.
If Xcode requires setup, report that requirement. Do not remove system files manually.
Report free space before and after cleanup. Use the difference in `df -k "$HOME"` for the net change.
List skipped groups and failures. For B, verify the build cache and container status after cleanup.

## Read-only audit

1. Record free space with `df -k "$HOME"`. Run the cache preview.
2. Use `du -x -k -d 1 "$HOME"` to find large directories. Inspect large children separately.
   Include `~/Library/Application Support`, `~/Library/Caches`, `~/.cache`, Downloads and the Trash.
   Report access errors as unknown sizes. Do not request elevated access.
3. Inspect `~/.linear/local-coding-worker`. Separate worktrees, shared disk images and agent packages.
   Check `~/.linear/db-dumps` and database snapshots in projects.
4. Check `~/Code` and Workbench for `node_modules`, `target`, `.next`, `dist`, `build` and `.turbo`.
   Count nested output only once. Check both `~/.local/share/pnpm/store` and `~/Library/pnpm/store`.
   Include Yarn and Cargo caches in addition to C and D.
5. For a running local Docker engine, use `docker system df -v` with its explicit local context.
   Report images, containers, volumes and build cache separately. Count the host VM disk only once.
6. Measure Xcode DerivedData, Archives and simulator devices under `~/Library/Developer`.
   Check simulator caches and runtime disk images. Avoid counting a mounted volume and its backing image twice.

### Protect local work

Find checkouts under project roots, Workbench and `~/dotfiles`. Include `.git` files and directories.
Check linked worktrees with `git worktree list --porcelain`. Include nested Workbench APFS volumes.
Use `GIT_OPTIONAL_LOCKS=0` and `GIT_NO_LAZY_FETCH=1`. Run these commands in each checkout.

```sh
git status --porcelain=v1 --untracked-files=all --ignore-submodules=none
git rev-list --count HEAD --not --remotes
git stash list --format='%gd'
```

List dirty checkouts and commits absent from local remote references separately. Check upstreams with `git branch -vv`. Report missing upstreams and failed checks.
Local references can be stale. Protect unverified checkouts, local work, stashes and shared Git data.
Never remove a checkout with uncommitted or unpushed changes.
For clean Workbench checkouts, suggest archiving the corresponding sessions. Wait for explicit approval before archiving. Never delete their folders.
The cache helper does not archive sessions or remove checkouts.

### Report

Show the ten largest distinct items in a table. Include size in GiB, purpose and removal risk.
Use **Safe** for regenerable data and **Care** for personal files, active dependencies and uncertain data.
Show A–F with current estimates. Keep the letters stable across runs.
Do not add parent and child sizes. Shared blocks and virtual disks can change the actual savings.
