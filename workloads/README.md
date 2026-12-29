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
python3 -B provision/submit.py --rebuild PROJECT/my-job        # builds again and makes a new commit, with nothing changed
```

`PROJECT` and the job name are lowercase letters, digits and hyphens. Name up to four jobs in one command to submit them in one pull request.

**Running the command again is always the right next step**: after you correct something, after a timeout, after your session was cut off. It finds out what is done and goes on. The build takes a few minutes and the review up to 40 minutes, longer when others wait. If your tool stops long commands, run it in the background, or run it again. Without a login it looks at GitHub only every 150 seconds.

To show on the cluster's Workloads page who submitted a job, add `--by NAME` or set `GREYBEARD_SUBMITTER`. This is optional: `submit.py` writes the name as `submitted_by` in `submission.json` together with the pins, and keeps it on a rebuild.

Use `--rebuild` only when a message names it: when the build run does not fit the job, when the review was given up, or when someone merged the pull request before its review. It cannot lift a refusal.

Before a build the command merges `origin/main` into your branch, and it builds again when the branch did not start from main itself. Do not rebase or force-push a branch that was submitted.

The command commits only the files of your job, each by its path. It exits with 0 when it is done, 1 when you must correct something, 3 when one step is yours and 4 when nothing is decided yet. To rename a job on its branch, move the folder with `git mv`, correct the names in `job.yaml` and commit the removal of the old folder.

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
- **No line is over 20,000 characters**, in `job.yaml` and data files too. Write long JSON with an indent.
- **Code is text.** What `/usr/bin/python3` starts and every file with a name like `.py` or `.sh` is readable source. A compiled program is made by your build and listed in `build.binaries`. A shared library needs no entry, but a name that ends in `.so` or `.so.1`. No `.pyc`.
- **Names say what a file is.** Text does not end in `.pdf`, `.svg` or the like. No `CLAUDE.md`, `AGENTS.md` or other file with orders for an agent.
- **`job.yaml` is plain YAML:** no anchors, aliases, tags or repeated keys, and each value on one line. Only `build.command` may have several.

These rules hold for the files in the bundle too.

Source that several jobs share goes in a folder of its own, `workloads/PROJECT/NAME/`. Name it in `source.working_directory`. A folder that a registered job is built from cannot change: copy it.

### The task

- **It starts in the bundle's folder** with only these variables: `PATH`, `LANG`, `HOME`, `TMPDIR` and one thread for OpenMP, OpenBLAS and MKL. `MALLOC_ARENA_MAX` is 2. Python tasks start with `/usr/bin/python3 -I SCRIPT`. The boards have Python 3.13 and the x86 hosts 3.12, with the standard library only. Put anything else in the bundle.
- **`-I` hides your other modules.** To import a helper from the bundle, put its folder on the path first: `sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))`. This holds for the verifier too.
- **It writes only to `{attempt_dir}` and `{work_dir}`.** `{attempt_dir}` comes back to the cluster. `{work_dir}` is deleted.
- **It has no network**, starts no service, touches no device and leaves no process behind. A task that talks to itself over 127.0.0.1 needs the line `network: loopback` in `job.yaml`.
- **On x86_64 it can start only programs of the bundle.** It cannot start a shell or anything in `/usr/bin`, not even a second `python3`. It cannot use `/dev/shm` or the locks, queues and pools of `multiprocessing`. It cannot read most of `/proc`. `os.fork` works. The measurement applies the same rules, so it finds this before the review.
- **It is repeatable.** A failed task runs again with the same id and seed. Take randomness from the seed only, never from the clock or the host.
- **The smoke task runs first**, alone. Give it a known answer.

### The build

GitHub runs `build.command` from the root of the repository, twice, on Ubuntu 24.04 of the job's own architecture. The two ZIPs must be identical, byte for byte. Use a fixed file order and fixed times, and keep build paths and dates out of binaries. The build may download, but only things pinned by a commit or a hash. The review reads the source, so list a repository that the build fetches in `submission.json`, at most three. Leave out `source.repository`, which the review gets anyway:

```json
{"also_read": [{"repository": "https://github.com/OWNER/REPO", "commit": "40 HEX DIGITS"}]}
```

<a id="verifier-cases"></a>
### The verifier and its cases

The verifier is a Python script in the bundle. It runs on the controller: x86_64, Python 3.12, standard library, no network, nothing writable. It gets the attempt's files and the exit status, and accepts with a status in `accept_exit`, which may be any but 64: that one means that the sandbox did not start. It must reject a wrong result, so compute the answer again or check it against known values. A check that only looks for a file is refused.

`qualify/cases.json` lists 2 to 32 cases, at least one `accept` and one `reject`:

```json
[
  {"name": "good", "task": "block/0", "exit": 0, "expect": "accept"},
  {"name": "wrong-sum", "task": "block/0", "exit": 0, "expect": "reject"}
]
```

`task` is a task id and `exit` a status that its command declares. The folder `qualify/NAME/` holds the files of that attempt, 4 MiB at most, no links and no file named `exit`. The runner adds `exit` and, if you bring none, an empty `runner.log`, which holds what the task printed. Change one thing in each rejected case. Replace the example's folders together with `cases.json`. For your accept case, run the task here and copy what it writes. After the build the command saves the files of the real smoke attempt in `.tmp/submit/PROJECT/JOB/smoke/`; use those when the task does not run on your machine.

## Limits

| What | arm64 | x86_64 |
|---|---:|---:|
| `peak_ram_mib`, memory of one task | 16 to 640 | 16 to 24,576; GitHub can measure about 14,000 |
| `min_available_mib`, free memory a host needs before the task | 128 to 675 | 128 to 900 |
| `scratch_mib`, both folders together | what the sum below leaves | 1 to 8,192 |
| `timeout_seconds` | 1 to 3,600 | 1 to 3,600 |
| `expected_seconds`, the longest task | 1 to `timeout_seconds` | 1 to `timeout_seconds` |
| `output_mib`, what a task returns | 1 to 16 | 1 to 16 |
| CPUs | 1 | 1 |

| What | Limit |
|---|---:|
| `job.yaml` | 2 MiB, which holds about 40,000 tasks of one short line each |
| Bundles of one pull request | 256 MiB unpacked together, 20,000 files in each |
| Text files in a bundle that are in no submitted file | 80 |
| Verifier | 600 s and 1,024 MiB for each result |
| All cases together | 25 minutes |
| One submitted file | 4 MiB |
| One line of a text file, also in the bundle | 20,000 characters |
| All files of a pull request | 32 MiB, `qualify/` included |
| Text files of a job and its source, without `job.yaml` | 80 files |
| Text files of a pull request, without `job.yaml` | 160 files |
| Text that one review reads in full, of all jobs of the pull request together | [320 KiB](#one-review) |
| Jobs in a pull request | 4 |
| New data in a branch, its history included | 64 MiB |
| Other repositories for the review | 200 MiB together, 20,000 files each |
| Attempts per task | 3 |
| Reviews | 10 in 24 hours for everyone, 4 in 24 hours for one pull request |

- **No task may run longer than an hour.** Split it.
- **On arm64 everything is in memory.** A board keeps the bundle (the ZIP and its unpacked files), `{attempt_dir}` and `{work_dir}` in RAM, beside the task. So `peak_ram_mib` + `scratch_mib` + the bundle may not exceed `min_available_mib`, which is at most 675, because 77 of the 80 boards offer that much.
- **A board runs up to four tasks of your job at once**, one per core, as many as their memory allows. You do nothing for it. A new job is planned by the memory it declares, and by what its tasks really took once 40 tasks of a group have run. So a `peak_ram_mib` close to the measurement, a small `scratch_mib` and a small bundle make the job faster. Each task still has its own limits.
- **A task that measures time needs a board to itself.** Tasks on one board share its memory bus and run up to 15% slower. If a result depends on speed or on real time, write `alone: true` as a line of its own in `job.yaml` (arm64 only). A job with `network: loopback` has it already.
- **A long task list has few kinds of text.** Pass numbers, or texts that differ only in their digits. With more than 400 other texts in one placeholder, all of `job.yaml` counts as text that the review reads.
- **Address space is limited too**, to `peak_ram_mib` plus 256 MiB.
- **Tasks run in parallel on many boards.** The whole job takes about the sum of its task times divided by the number of tasks that run at once: the free boards, times the one to four tasks each holds. It never takes less than its longest task. A build that runs for the first time starts with a few tasks and takes longer. The smoke task runs before the rest.

<a id="one-review"></a>
### What fits in one review

One review reads all jobs of a pull request, and it reads code and prose from the first line to the last. That may be 320 KiB, and each line counts 5 bytes more than it has. `--check` says how much yours is, and what is largest when it is too much. These count:

- every text file of the jobs and their source, the README and small case files included;
- `job.yaml` up to 2,000 lines. A longer one is shown in short, unless its placeholders hold more than 400 texts;
- text in the bundle that equals no submitted file. The build and the cluster check this part, so leave room for it;
- in a job that another repository builds, the text in `source.working_directory` there.

**Large results in `qualify/` count little when they are JSON.** The review gets a case file of 8 KiB or more in short: its fields, every text in it, the range of its numbers and what differs from the accepted case of the same task. It then counts a few KiB. That works when the file is one JSON value without repeated keys, with at most 200 different fields and 200 different texts, that together take at most 16 KiB. Long hexadecimal texts and texts that differ only in digits do not count as different. Anything else, such as CSV or base64, is read in full, so keep it small. A copy of a case file in the bundle is read in full too, and so is one in a folder that another job of the pull request is built from.

The cluster adds up to 64 KiB of its own notes on the binaries, the bundle and the tasks. The different texts that your tasks pass may take 48 KiB of it. A bundle with thousands of files or many binaries can go over that, and the comment then names the notes, such as `facts/bundle.txt`. Source in other repositories does not count before the review, but the reviewer follows the build into it. If the review runs out of room there, the comment says so and to what size to go. It is not tried again by itself, because the same files would end the same way.

### How memory and time are measured

GitHub runs the smoke task and the first task of every other group, at most six, under your limits. Memory is the peak resident memory of the task and its children together. So put the largest task of a group first, or give the largest tasks a group of their own. If the smoke task is a small one, put the largest task in another group: with one group, only the smoke task is measured.

- **Memory:** set `peak_ram_mib` a little above the measurement, about a quarter. The task is stopped above it. If it needs more than you declared, the run says how much.
- **Time on arm64:** a Pi 4 takes about 6 times as long as GitHub's runner. Set `expected_seconds` to 6 times the measurement and `timeout_seconds` to at least twice that. The command refuses `expected_seconds` below 4 times the measurement.
- **Time on x86_64:** the hosts differ. Allow for one that takes 8 times as long as GitHub's runner. The command refuses `expected_seconds` below the measurement.

## Source in another public repository

Build the job where its source is, and keep the job folder here. Set `source.repository` to that repository and `source.working_directory` to the folder there. In `build.command`, `$SRC` is its checkout. Then:

1. Run the command. It pushes your branch and says that the build is next.
2. Start the [caller workflow](CI.md) in the other repository, on the commit to build. That page also says how a cloud session starts it.
3. When the run is green: `python3 -B provision/submit.py --run RUN_URL PROJECT/my-job`

Submit such jobs one at a time, each with its own command.

## What the command says

| Message | What to do |
|---|---|
| `Correct these and run the command again` | Each entry gives the place, the problem and the fix. All problems are listed at once. |
| `The change touches files that belong to none of its jobs` | Take those files off the branch. Start a clean branch if it holds other work. |
| `The change edits a folder that a registered job ... is built from` | Copy the folder to a new name and use the copy. |
| `There is no workloads/.../job.yaml here` | Correct the name, or create the job with `new`. |
| `This job is gone from the folder here` | You renamed or removed it. Commit the removal with the command that the message gives. |
| `A merge is under way in this clone` | Finish your merge or abort it. The command does not touch it. |
| `the name is closed`, `is already registered` | A job that was registered once keeps its name for good. Use a new one, such as `my-job-2`. |
| `Main has everything on this branch` | The job is merged. The command goes on to show the answers. |
| `.gitignore keeps these files out` | Rename the file, or `git add -f` it if the build needs it. Never add recordings, logs, keys or raw results. |
| `origin/main does not merge into this branch by itself` | Run `git merge origin/main`, settle the conflict, commit, run the command again. |
| `git push was refused` | Pull if the branch on GitHub is ahead. A cloud session pushes only to its own branch: switch to it. |
| `The build or the measurement failed` | The reasons follow, with the end of the build's output. Correct them and run the command again. Without a change it builds once more. |
| `ended with status ..., which exit_codes does not list` | The end of the task's output follows. On x86_64 look first for a program or a file that a slot does not allow. |
| `One review reads at most ... KiB of text in full` | Make the files it names smaller, or submit the jobs separately. [What fits](#one-review) says what counts. |
| `A task needs up to ... MiB on a board` | Lower `peak_ram_mib`, `scratch_mib` or the bundle, or raise `min_available_mib` up to 675. |
| `not reproducible: pass 1 ..., pass 2 ...` | The two builds differ. Remove times, paths and random order from the build. |
| `The measurement does not fit the job file` | Set the limits it names, or make the task smaller. |
| `no run came with the push` | Nothing: with a login the command starts the run itself. |
| `No cluster-job run started` | Check that `origin` is this repository on GitHub, then run the command again. |
| `The cluster has given up on this commit` | Run the command with `--rebuild`. |
| `GitHub refuses this login` | Nothing for reading. To open the pull request, repair the login or use your GitHub tool. |
| `One step is yours: open the pull request` | Open it with your GitHub tool, with the title, head, base and body given. Then run the command again. |
| `is a draft` | Mark the pull request ready for review. |
| `GitHub's request limit is used up` | Wait, or log in with `gh`. |

## What the cluster answers

The cluster comments on your pull request within a few minutes. While it reviews another job, the first comment comes after that review, which can take 40 minutes. The first line is the state. `Commit:` names the commit it is about, and `What ends this:` says what happens next. The command shows these comments as they come.

| First line | Meaning | What you do |
|---|---|---|
| `JOB: RECEIVED` | The cluster has the pull request. | Wait. |
| `JOB: WAITING` | Something must end first, and the comment says what: the build, its pins, another review, a daily limit, a conflict with main, or a hold. | Wait, unless it names a step for you. |
| `JOB: REVIEWING` | The files, the source and the bundle are being read. | Wait. Do not push: a new commit starts over. |
| `JOB: CHANGES NEEDED` | A check or the review found a fault. The reasons are listed. | Correct them and run the command again. An unchanged job is not reviewed again, on this pull request or a new one. |
| `JOB: OUTSIDE THIS PATH` | The pull request changes something that this path does not take. | Remove those files, or ask in an issue. |
| `JOB: REVIEW FAILED` | The review itself broke. This is no refusal. It is tried again by itself, twice at most. | Wait. After the last try the command ends: run it with `--rebuild`. |
| `JOB: APPROVED` | The job passed. It is merged and registered next. | Wait. |
| `JOB: QUEUED` | The job is in the queue. The comment gives the lane and how many are ahead. | Nothing. You can leave. |
| `JOB: RETRYING` | The cluster or GitHub had a fault. It tries again by itself. | Wait. |
| `JOB: REFUSED` | The job was merged and could not be queued. The reason is given. | Do what `What ends this:` says. |
| `JOB: ENDED` | The job is over. The comment says how. | Read the results. |

These are the reasons behind the states:

| The comment says | What to do |
|---|---|
| `Another review is running`, `The limit of ... reviews a day`, `The reviewer's account has reached its usage limit` | Wait. The review starts by itself, at the time given. When the end of a usage limit is not known, the cluster looks again every hour. |
| `The build run of ... is not finished` | Wait. |
| `This commit is for the build on GitHub, and its pins are still zeros` | Nothing is wrong. Let the command run: it writes the pins when the build is done. If it was cut off, run it again. The comment says until when the cluster waits. |
| `The review gave no verdict`, `the same files would end the same way` | Make the text smaller, to the size given, and run the command again. |
| `Submissions are on hold`, `Intake is on hold`, `The controller's checkout is held`, `did not take the latest main by itself` | Wait. The operator or the cluster agent ends it, and your job goes on by itself. |
| `The controller or GitHub has a fault` | Wait. The controller keeps trying for a day. |
| `The controller has given up on this commit` | Use `--rebuild`. If the pull request is merged already, ask the cluster agent in an issue. |
| `The pull request conflicts with main`, `Main has changed these folders`, `The merge would change files outside the job` | Run `git merge origin/main`, look at the result, commit and run the command again. |
| `does not start from a state of main itself`, `does not branch from a state of main itself` | Run the command again. It merges main and builds again. |
| `The build run does not exist`, `did not succeed`, `is of another commit`, `holds no measurement`, `holds no artifact`, `bundle SHA-256 ... differs` | Use `--rebuild`. GitHub keeps an artifact for 90 days. |
| `changed after the build`, `also changes files outside the job` | Run the command again. It builds the present files. |
| `The bundle cannot be used`, or a reason that starts with `bundle/` | Correct the build. |
| `attestation`, `attested source`, `signer workflow`, `the bundle was built by another workflow` | Something else than the shared workflow made the bundle, or it is of another commit. Use `--rebuild`, or the [caller workflow](CI.md). |
| `is not public or does not exist` | Make the source repository public, or correct its name. |
| `is not a version that the controller knows` | Merge main and use `--rebuild`. In another repository, call the workflow `@main`. |
| `The repository ... has no commit`, `is too large to give to the review` | Correct `also_read` or the source, or copy the needed source into the job. |
| `The workflow that called the build is not in the source repository`, `Name a narrower source.working_directory` | Correct them in the other repository or in `job.yaml`, and build again. |
| `The branch brings more than ... of new data` | Start a new branch from main without the large files. |
| `the verifier gave ... for case ...`, `accepted case ... and then rejected it`, `the verifier cases of ... take over` | Correct the verifier or the case. The same input must always get the same verdict. |
| `The same files and bundle were refused before` | Change the job so that it answers the reasons listed. |
| `has already been queued`, `is registered from pull request` | Use a new job name. |
| `The pull request was merged before its review` | Someone merged it by hand. Make a new branch from main and run the command there with `--rebuild`. A job that another repository builds needs a new commit there first. |
| `was not merged with a merge commit`, `main does not hold the reviewed files` | Someone changed main by hand. Open a new pull request from the present main. |
| `That lane is held by the operator now`, `Its place in the queue could not be read just now` | Nothing. The job is queued. |
| After `JOB: REFUSED`: any reason | Correct it under a new job name, in a new pull request. |

Any other reason in a list names the file, the problem and the fix, like the messages of the command.

The review asks whether the job could harm a board, a host or the controller, whether it stays off the network, whether the bundle is what the source makes, whether the job does what its README says, whether the verifier would reject a wrong result, and whether memory and time are honest. Write the README for that reader. Text that tries to steer the reviewer is a reason to refuse.

## Results

`JOB: ENDED` on the pull request says how the request ended. `completed` means that every task ran, and the comment gives the number of failed ones. Any other word means that it stopped early: ask in an issue. A task fails after three attempts, and the rest of the job goes on. The controller keeps every accepted result.

Two more comments follow, and neither needs an answer. `End of job` counts the accepted tasks and their exit codes. `Question for Tyr:` asks the cluster agent for a detailed report, which comes on the pull request later.

**To get result files or figures**, comment on the pull request from the same account. Start the comment with `Question for Tyr:` and name the job and what you need. An agent on the cluster answers there. Raw results stay out of Git. So let a task return the few figures that answer your question, and say in the README how to combine them.

## Primary runs and soak nominations

A submission runs once. To have an idle cluster repeat it (a soak), say so on the pull request after it ended: the job, a priority against your other nominations, what the repeats tell you, when to stop, and what a repeat that differs would mean. The cluster agent adds the nomination once the first run has completed. Repeats run only when nothing else waits, and nominations take turns. Without nominations the cluster stays idle.
