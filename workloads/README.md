# Submit a job to the Greybeard cluster

This page is all you need. You write a small folder, run one command, and the cluster does the rest: it builds and measures your job on GitHub, reviews it, merges it, queues it and reports on your pull request. No person acts in between.

The cluster has 80 Raspberry Pi 4 boards with 1 GB of memory each (`arm64`) and a few x86 hosts (`x86_64`). A job is a list of independent tasks. Each task is one offline process on one CPU for at most an hour. It writes small result files, and your verifier judges them.

Restricted jobs do not use this path: the cluster agent takes them, so open an issue.

## Submit

You need a clone of [this repository](https://github.com/Alex-Pennington/greybeard-pi-cluster) that can push to a branch, Python 3.12 or later with PyYAML, and git. The pull request must come from the account `Alex-Pennington`. `gh` or a `GH_TOKEN` helps and is not required.

```sh
git switch -c submit/my-job origin/main                        # in a cloud session: stay on your own claude/ branch
python3 -B provision/submit.py new PROJECT/my-job              # copies a small job that works as it is
# Replace the task, the verifier, the cases and the README with yours.
python3 -B provision/submit.py --check PROJECT/my-job          # says what is wrong; sends nothing
python3 -B provision/submit.py PROJECT/my-job                  # submits, and follows it until it is queued
```

`PROJECT` and the job name are lowercase letters, digits and hyphens. Name several jobs in one command to submit them in one pull request.

**Running the command again is always the right next step**: after you correct something, after a timeout, after your session was cut off. It finds out what is done and goes on. The build takes a few minutes and the review up to an hour or so, longer when others wait. If your tool stops long commands, run it in the background, or run it again.

Before a build the command merges `origin/main` into your branch, and it builds again when the branch did not start from main itself. Do not rebase or force-push a branch that was submitted.

The command commits only the files of your job, each by its path. It exits with 0 when it is done, 1 when you must correct something, 3 when one step is yours and 4 when nothing is decided yet.

## What to write

`new` gives you these files in `workloads/PROJECT/JOB/`. Start from them: they are a complete job.

| File | What it is |
|---|---|
| `job.yaml` | The declaration: tasks, commands, limits. Its comments explain every line. |
| `task.py` | The work. A compiled program is fine too: build it in `build.sh` and list it in `build.binaries`. |
| `verify.py` | Accepts a result only when it is right. |
| `build.sh` | Writes `$OUT/JOB.zip`, the bundle with everything that the task and the verifier need. |
| `qualify/` | Small cases that prove the verifier. |
| `README.md` | The question, how to reproduce one task, what the verifier checks, and what would make the answer wrong. |

`submit.py` writes the zeros in `job.yaml` (commit and hashes), the measured lines of the README and `submission.json`. Leave them to it.

The review reads every file as it is, so:

- **Text is plain UTF-8** with visible characters, tabs and newlines: no lone carriage return, no zero-width or direction characters, no other source encoding.
- **Code is text.** A script, and any file that a command starts, is readable source or a program that your build compiled. No `.pyc`.
- **Names say what a file is.** Text does not end in `.pdf`, `.svg` or the like. No `CLAUDE.md`, `AGENTS.md` or other file with orders for an agent.
- **`job.yaml` is plain YAML:** no anchors, aliases, tags or repeated keys, and each value on one line. Only `build.command` may have several.

These rules hold for the files in the bundle too.

Source that several jobs share goes in a folder of its own, `workloads/PROJECT/NAME/`. Name it in `source.working_directory`. A folder that a registered job is built from cannot change: copy it.

### The task

- **It starts in the bundle's folder** with only these variables: `PATH`, `LANG`, `HOME`, `TMPDIR` and one thread for OpenMP, OpenBLAS and MKL. Python tasks start with `/usr/bin/python3 -I SCRIPT`. The boards have Python 3.13 and the x86 hosts 3.12, with the standard library only. Put anything else in the bundle.
- **It writes only to `{attempt_dir}` and `{work_dir}`.** `{attempt_dir}` comes back to the cluster. `{work_dir}` is deleted.
- **It has no network**, starts no service, touches no device and leaves no process behind. A task that talks to itself over 127.0.0.1 needs the line `network: loopback` in `job.yaml`.
- **It is repeatable.** A failed task runs again with the same id and seed. Take randomness from the seed only, never from the clock or the host.
- **The smoke task runs first**, alone. Give it a known answer.

### The build

GitHub runs `build.command` from the root of the repository, twice, on Ubuntu 24.04 of the job's own architecture. The two ZIPs must be identical, byte for byte. Use a fixed file order and fixed times, and keep build paths and dates out of binaries. The build may download, but only things pinned by a commit or a hash. The review reads the source, so list a repository that the build fetches in `submission.json`, at most three:

```json
{"also_read": [{"repository": "https://github.com/OWNER/REPO", "commit": "40 HEX DIGITS"}]}
```

<a id="verifier-cases"></a>
### The verifier and its cases

The verifier is a Python script in the bundle. It runs on the controller: x86_64, Python 3.12, standard library, no network, nothing writable. It gets the attempt's files and the exit status, and accepts with a status in `accept_exit`. It must reject a wrong result, so compute the answer again or check it against known values. A check that only looks for a file is refused.

`qualify/cases.json` lists 2 to 32 cases, at least one `accept` and one `reject`:

```json
[
  {"name": "good", "task": "block/0", "exit": 0, "expect": "accept"},
  {"name": "wrong-sum", "task": "block/0", "exit": 0, "expect": "reject"}
]
```

`task` is a task id and `exit` a status that its command declares. The folder `qualify/NAME/` holds the files of that attempt, 4 MiB at most, no links and no file named `exit`. The runner adds `exit` and, if you bring none, an empty `runner.log`, which holds what the task printed. Change one thing in each rejected case. After the first build the command saves the files of the real smoke attempt in `.tmp/submit/PROJECT/JOB/smoke/`: copy them for your accept case.

## Limits

| What | arm64 | x86_64 |
|---|---:|---:|
| `peak_ram_mib`, memory of one task | 16 to 640 | 16 to 24,576; GitHub can measure about 14,000 |
| `min_available_mib`, free memory a host needs before the task | 128 to 675 | 128 to 900 |
| `scratch_mib`, both folders together | 1 to 1,024 | 1 to 8,192 |
| `timeout_seconds` | 1 to 3,600 | 1 to 3,600 |
| `expected_seconds`, the longest task | 1 to `timeout_seconds` | 1 to `timeout_seconds` |
| `output_mib`, what a task returns | 1 to 16 | 1 to 16 |
| CPUs | 1 | 1 |

| What | Limit |
|---|---:|
| Tasks in a job | 100,000, in a `job.yaml` of at most 1 MiB |
| Bundle | 512 MiB unpacked, 20,000 files |
| Verifier | 600 s and 1,024 MiB for each result |
| All cases together | 25 minutes |
| One submitted file | 4 MiB |
| All files of the job and its source | 32 MiB, `qualify/` included |
| Text files among them | 80 files, 1 MiB |
| Attempts per task | 3 |
| Reviews | 10 in 24 hours for everyone, 4 in 24 hours for one pull request |

- **No task may run longer than an hour.** Split it.
- **Set `min_available_mib` above `peak_ram_mib`.** Of 80 boards, 77 offer 675 MiB. A higher floor would keep the job off them.
- **Address space is limited too**, to `peak_ram_mib` plus 256 MiB.

### How memory and time are measured

GitHub runs the smoke task and the first task of every other group, at most six, under your limits. Memory is the peak resident memory of the task and its children together. So put the largest task of a group first, or give the largest tasks a group of their own.

- **Memory:** set `peak_ram_mib` a little above the measurement, about a quarter. The task is stopped above it. If it needs more than you declared, the run says how much.
- **Time on arm64:** a Pi 4 takes about 6 times as long as GitHub's runner. Set `expected_seconds` to 6 times the measurement and `timeout_seconds` to at least twice that. The command refuses `expected_seconds` below 4 times the measurement.
- **Time on x86_64:** the hosts differ. Allow for one that takes 8 times as long as GitHub's runner. The command refuses `expected_seconds` below the measurement.

## Source in another public repository

Build the job where its source is, and keep the job folder here. Set `source.repository` to that repository and `source.working_directory` to the folder there. In `build.command`, `$SRC` is its checkout. Then:

1. Run the command. It pushes your branch and says that the build is next.
2. Start the [caller workflow](CI.md) in the other repository, on the commit to build.
3. When the run is green: `python3 -B provision/submit.py --run RUN_URL PROJECT/my-job`

## What the command says

| Message | What to do |
|---|---|
| `Correct these and run the command again` | Each entry gives the place, the problem and the fix. All problems are listed at once. |
| `The change touches files that belong to none of its jobs` | Take those files off the branch. Start a clean branch if it holds other work. |
| `The change edits a folder that a registered job ... is built from` | Copy the folder to a new name and use the copy. |
| `the name is closed`, `is already registered` | A job that was submitted once keeps its name for good. Use a new one, such as `my-job-2`. |
| `Main has everything on this branch` | The job is merged. The command goes on to show the answers. |
| `.gitignore keeps these files out` | Rename the file, or `git add -f` it if the build needs it. Never add recordings, logs, keys or raw results. |
| `origin/main does not merge into this branch by itself` | Run `git merge origin/main`, settle the conflict, commit, run the command again. |
| `git push was refused` | Pull if the branch on GitHub is ahead. A cloud session pushes only to its own branch: switch to it. |
| `The build or the measurement failed` | The reasons follow, with the end of the build's output. Correct them and run the command again. Without a change it builds once more. |
| `not reproducible: pass 1 ..., pass 2 ...` | The two builds differ. Remove times, paths and random order from the build. |
| `The measurement does not fit the job file` | Set the limits it names, or make the task smaller. |
| `No cluster-job run started` | Check that `origin` is this repository on GitHub, then run the command again. |
| `One step is yours: open the pull request` | Open it with your GitHub tool, with the title, head, base and body given. Then run the command again. |
| `is a draft` | Mark the pull request ready for review. |
| `GitHub's request limit is used up` | Wait, or log in with `gh`. |

## What the cluster answers

The cluster comments on your pull request within a few minutes. The first line is the state. `Commit:` names the commit it is about, and `What ends this:` says what happens next. The command shows these comments as they come.

| First line | Meaning | What you do |
|---|---|---|
| `JOB: RECEIVED` | The cluster has the pull request. | Wait. |
| `JOB: WAITING` | Something must end first, and the comment says what: the build, another review, a daily limit, a conflict with main, or a hold. | Wait, unless it names a step for you. |
| `JOB: REVIEWING` | The files, the source and the bundle are being read. | Wait. Do not push: a new commit starts over. |
| `JOB: CHANGES NEEDED` | A check or the review found a fault. The reasons are listed. | Correct them and run the command again. An unchanged job is not reviewed again, on this pull request or a new one. |
| `JOB: OUTSIDE THIS PATH` | The pull request changes something that this path does not take. | Remove those files, or ask in an issue. |
| `JOB: REVIEW FAILED` | The review itself broke. It is tried again by itself, twice at most. | Wait. If the comment says that the tries are used up, do what it says. |
| `JOB: APPROVED` | The job passed. It is merged and registered next. | Wait. |
| `JOB: QUEUED` | The job is in the queue. The comment gives the lane and how many are ahead. | Nothing. You can leave. |
| `JOB: RETRYING` | The cluster or GitHub had a fault. It tries again by itself. | Wait. |
| `JOB: REFUSED` | The job was merged and could not be queued. The reason is given. | Do what `What ends this:` says. |
| `JOB: ENDED` | The job is over. The comment says how. | Read the results. |

The review asks whether the job could harm a board, a host or the controller, whether it stays off the network, whether the bundle is what the source makes, whether the job does what its README says, whether the verifier would reject a wrong result, and whether memory and time are honest. Write the README for that reader. Text that tries to steer the reviewer is a reason to refuse.

## Results

`JOB: ENDED` on the pull request says whether the job completed and how many tasks failed. A task fails after three attempts, and the rest of the job goes on. The controller keeps every accepted result. Raw results stay out of Git, so ask for the files on the pull request.

## Primary runs and soak nominations

A submission runs once. To have an idle cluster repeat it (a soak), say so on the pull request after it ended: the job, a priority against your other nominations, what the repeats tell you, when to stop, and what a repeat that differs would mean. The cluster agent adds the nomination once the first run has completed. Repeats run only when nothing else waits, and nominations take turns. Without nominations the cluster stays idle.
