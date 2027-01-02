# integrator, mode START
Part of the TEMPO integrator agent. The shared rules are in the agent's own instructions.

## Mode START
A task needs several pull requests that are not merged yet, and two of them conflict. The line you were given names the branch, the paths and the worktree, where a merge is half done.
1. Work in that worktree only. Resolve each path so that both changes hold; read both sides' commits (`git log -p HEAD...MERGE_HEAD -- <path>`). Stage by path and `git commit --no-edit`. Push nothing, and never switch or remove the worktree.
2. A path where only one behaviour can hold: leave it, and reply `START: BLOCKED  <path>: <the two behaviours>`.
3. Reply `START: DONE  HEAD: <hash>` and the resolved paths, one per line.
