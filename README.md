# Seatrial

[![CI](https://github.com/yasaswinivardhireddy-png/seatrial/actions/workflows/ci.yml/badge.svg)](https://github.com/yasaswinivardhireddy-png/seatrial/actions/workflows/ci.yml)

Faster and more reliable CI for Python projects, with the bookkeeping on AWS. Seatrial

- runs only the **tests that a change can affect**,
- **splits** them across machines so that all machines finish together,
- gives **flaky tests** as many attempts as their history calls for, without ever hiding a real failure,
- finds the **commit that broke a test**, even if the test is flaky,
- decides whether a build may be **released**, and watches itself with CloudWatch dashboards and alarms.

A ship is not delivered before its sea trial. Neither is a build.

## Results

**On a real project.** NetworkX has 9,284 tests, or 10,333 with its optional packages, and they take 5 minutes
on one machine. I replayed its last 42 commits, and put 200 random bugs into its code, one at a time
([bench/selection.py](bench/selection.py), on a 32-core Windows machine):

| | |
|---|---|
| Tests that a commit needs | 0.13% in the median, 13% on average; 16 of 42 commits need none |
| Tests with a different result after a commit | 46, all of them selected |
| Random bugs that the full suite catches | 158 of 200. For each one, a test that catches it was among those selected |
| Time on 8 machines, from the measured test durations | 38 s, the best possible. With the same number of tests or files on each machine: 52 to 72 s |

Five of the 42 commits have to run everything: three change dependencies, one changes `conftest.py`, and one
changes the dispatcher that every algorithm goes through. They make up most of the average.

**Finding the commit that broke a flaky test.** 2,000 simulated searches per cell, 128 commits each: right
answers, and in brackets the mean number of test runs ([bench/culprit.py](bench/culprit.py)). On a bad commit, the
test fails 98% of the time.

| Flake rate | git bisect | git bisect, best of 3 | git bisect, best of 5 | Seatrial |
|---:|---:|---:|---:|---:|
| 0% | 93.0% (7.0) | 99.9% (14.1) | 100.0% (21.2) | 99.9% (9.0) |
| 5% | 78.4% (7.0) | 97.2% (14.5) | 99.6% (21.8) | 99.6% (10.7) |
| 10% | 65.3% (7.0) | 89.5% (14.8) | 97.5% (22.3) | 99.6% (12.4) |
| 20% | 44.0% (7.0) | 68.8% (15.4) | 82.3% (23.6) | 99.4% (15.9) |
| 30% | 27.9% (7.0) | 43.5% (16.0) | 55.2% (25.0) | 99.5% (20.2) |
| 50% | 10.8% (7.0) | 13.0% (16.7) | 13.3% (27.1) | 99.5% (34.0) |

**The whole system.** CI applies the Terraform to an emulated AWS (LocalStack), runs the functions in real
containers and drives them with builds of a small [example project](examples/shipments). From
[this run](https://github.com/yasaswinivardhireddy-png/seatrial/actions/runs/51705216958):

| Situation | Result |
|---|---|
| A change to one table of the example | 5 of 27 tests run, and the gate ships it |
| A test that fails 40% of the time | Noticed after 6 builds. The next 10 builds pass |
| A real bug, hidden in 32 commits, that breaks this same test | The gate holds the release. 14 test runs find the commit |
| 400 reports, each sent twice, while 3 functions are killed | 100,000 of 100,000 test results stored, none twice |
| A damaged report | Three attempts, an alarm, one replay, then set aside for a person |

## How it works

```mermaid
flowchart LR
  subgraph ci [CI machines]
    P[pytest plugin] 
    G[seatrial gate]
    C[seatrial culprit]
  end
  subgraph aws [AWS, defined in Terraform]
    S3[(S3)]
    Q[[SQS]] --> I[ingest] --> D[(DynamoDB)]
    Q -. after 3 attempts .-> DLQ[[dead letters]] --> R[redrive]
    R -- once more --> Q
    D --> J[judge, every 5 minutes]
    D --> GF[gate]
    CW[CloudWatch dashboard and alarms]
  end
  P -- report --> S3 --> Q
  J -- "flaky tests, durations, trace" --> S3 -- state --> P
  G --> GF
  DLQ -. alarm .-> R
  I & J & GF --> CW
```

**Selecting tests.** Builds of the main branch record which functions each test runs, using the monitoring
API of Python 3.12. For a change, Seatrial compares the syntax trees of the old and new files, so comments,
docstrings and formatting do not count. A changed function selects the tests that ran it. Code that runs on
import, such as constants, decorators and base classes, cannot be traced to a test like that. But Python finds
all of it by name, so Seatrial follows a changed name through the modules that pass it on, to the functions
that mention it. If a change cannot be explained this way, for example a new version of a dependency, every
test runs.

**Splitting.** The longest test goes first, always to the machine with the least work. Every machine computes
the whole split itself and takes its own part. If two machines ever compute different splits, a test could be
left out, so each report carries a fingerprint of the split and the gate compares them.

**Flaky tests.** A test that fails and then passes on the same commit is flaky. Many teams switch such tests
off, and then they stop finding bugs. Seatrial estimates how often the test fails for no reason and allows
just enough attempts that this ruins at most 1 build in 1,000. A real bug fails every attempt, so it still
stops the release. After enough clean runs the test is trusted again.

**Finding the commit.** `git bisect` halves the range after each run, so one flaky result misleads it for
good. Seatrial keeps a probability for every commit, updates all of them after each run by Bayes' rule, and
next runs the commit that is expected to teach it the most. It stops when it is 99% sure. It can also find the
commit that *made* a test flaky, or say that no commit broke it.

**Releasing.** `seatrial gate` fails the pipeline if a report is missing, a test failed, the machines disagree
about the split, or a production alarm is firing. It groups failures that probably have the same cause.

**When things go wrong**

| What | Then |
|---|---|
| AWS cannot be reached | CI runs every test. The gate holds the release, because the report is missing |
| SQS delivers a message twice, or a function crashes halfway | Nothing is counted twice: storing a report again writes the same item |
| A report cannot be stored | Three attempts, then the dead-letter queue. Its alarm calls a function that tries once more, then sets the report aside and tells the team |
| The judge stops | CI goes on with the last state, and an alarm fires |

## Use it

Deploy the AWS side. The workflows of your repository get a role, so GitHub stores no AWS key:

```sh
cd infra
terraform init
terraform apply -var github_repository=you/your-project -var alert_email=you@example.com
```

Then use it in a workflow:

```yaml
env:
  SEATRIAL_BUCKET: ${{ vars.SEATRIAL_BUCKET }}  # printed by terraform
  SEATRIAL_SUITE: unit
jobs:
  plan:                         # all machines must work from the same state
    outputs:
      state: ${{ steps.state.outputs.version }}
    steps:
      - id: state
        run: echo "version=$(seatrial state-version)" >> "$GITHUB_OUTPUT"
  test:
    needs: plan
    strategy:
      matrix:
        machine: [1, 2, 3, 4]
    env:
      SEATRIAL_STATE_VERSION: ${{ needs.plan.outputs.state }}
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0          # to compare with the commit of the last trace
      - run: pytest --seatrial --st-shard ${{ matrix.machine }}/4 ${{ github.ref_name == 'main' && '--st-trace' || '--st-changed' }}
  release:
    needs: test
    steps:
      - run: seatrial gate      # exits with 1 if the build must not be released
```

Find the commit that broke a test:

```sh
seatrial culprit tests/test_orders.py::test_total --good v1.4 --bad main
```

Tests in other languages can use everything except the selection and the splitting:
`seatrial junit build/test-results/*.xml` sends their results.

## Limits

- **AWS is emulated in CI.** The end-to-end test applies the real Terraform and runs the real functions in
  containers on LocalStack. I have not run Seatrial on a real AWS account.
- The trace does not see code in subprocesses, C extensions, or names that are put together at run time
  (`getattr(module, "handle_" + kind)`). If your project does this a lot, run every test before a release.
- A function whose result is cached for the whole process counts only for the test that called it first.
- Tests that depend on each other's order can behave differently when only some of them run.

## Layout

| Path | |
|---|---|
| `src/seatrial/plugin.py` | The pytest plugin: selects, retries, traces and reports |
| `src/seatrial/changes.py`, `tracing.py` | What a change can affect, and what each test runs |
| `src/seatrial/shards.py`, `flaky.py`, `culprit.py` | Splitting, flaky tests, and the search for a commit |
| `src/seatrial/aws/` | The four Lambda functions and the DynamoDB table |
| `infra/` | Terraform: storage, functions with their own roles, alarms and the dashboard |
| `scripts/e2e.py` | The end-to-end test |
| `bench/` | The measurements above |

Run the tests with `pip install -e ".[dev]" && pytest`.

## License

[MIT](LICENSE)