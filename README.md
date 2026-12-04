# LLM Research Tool

Find problems in other fields where you can test your research method. Give this command-line tool a paper draft or research notes. A large language model (LLM) uses your method’s operating conditions and available resources to suggest where to try it and what to measure first.

- **Choose fields to explore.** Browse conferences and example experiments across 12 fields, or let the model suggest fields based on your draft. [Field and conference guide](docs/field_catalog.md)
- **Compare candidate applications.** The report compares up to three candidates. Open a candidate to see which passage in your draft motivated it, what baseline and metric to use, and what result would challenge the hypothesis.
- **Revisit a decision.** Record why you deferred a candidate or what you observed in a pilot experiment, then use that decision in a later run.

## Use your own draft

The example below uses Python 3.10 or later and the Codex command-line interface (CLI). Install the CLI, sign in with `codex login`, and run the commands from the repository root. The tool generates reports in Korean. [Codex CLI installation](https://developers.openai.com/codex/cli/)

### 1. Generate a report with `ask`

Describe how your method works, the conditions it requires, and the results you have measured. Save the text as UTF-8 and replace `DRAFT.txt` with its path. Choose a new directory for the output.

```bash
python3 -m research_tool ask --codex-exec --file DRAFT.txt --output-dir runs/first
```

With a sufficiently detailed draft, this makes **two LLM calls**. The first extracts the method from your notes. The second recommends fields and a first experiment for each.

Open `runs/first/report.md` to compare the proposed experiments and their assumptions. To focus on a field, list the available IDs with `python3 -m research_tool fields`, then add `--field FIELD_ID` to the command. To include relevant literature, attach an excerpt with `--source excerpt.txt`.

### 2. Record a decision with `decide`

Copy the candidate ID from its section in the report and substitute it for `CANDIDATE_ID`. Choose `accepted`, `deferred`, or `rejected` and give your reason.

```bash
python3 -m research_tool decide runs/first --candidate CANDIDATE_ID \
  --status deferred --reason "Revisit once the data for the experiment is available." \
  --output runs/decisions/decision.json
```

If you have run a pilot, add `--outcome "your observations"` to record what happened.

### 3. Update the candidate with `run`

Pass the directory containing the previous report and the decision file you just created.

```bash
python3 -m research_tool run runs/first --codex-exec \
  --history runs/decisions/decision.json --output-dir runs/second
```

Open `runs/second/report.md`. The report lists all candidates in their original order. The updated candidate’s section explains how your feedback affects the experiment and what to check next.

- To revisit a whole field, pass `--field FIELD_ID`. Repeat `--field` or `--history` to select multiple fields or decision files. Omitting both revisits all candidates.
- For another round of feedback, use `runs/second` as the input to `decide` and `run`. Give each new report its own output directory.
- To generate **new candidates** from the saved inputs, pass `runs/first/input` to `run`. To update candidates while preserving their IDs and order, pass `runs/first`.

## Commands and options

Use `python3 -m research_tool COMMAND [OPTIONS]`. Square brackets indicate optional arguments.

| Command | Purpose | LLM calls |
| --- | --- | --- |
| `fields` | List field names, IDs, and conferences. | None |
| `ask [TEXT] MODE` | Suggest fields and first experiments from research notes or a draft. | Depends on mode |
| `run DIRECTORY --output-dir NEW_DIR MODE` | Update a previous report or generate candidates from an input workspace. | Depends on mode |
| `search WORKSPACE` | Find evidence passages in saved sources, grouped by field. | None |
| `decide RUN_DIR --candidate ID --status STATUS --reason REASON --output FILE` | Save your decision about a candidate. | None |

An **input workspace** such as `runs/first/input` contains `method.json` and `corpus.json`. When reading a workspace, `search` and `run` check the input format and match quotations against the source text. A **run directory** such as `runs/first` contains the candidates in `result.json`. Pass it to `decide` to record a decision or to `run` to update a report using its saved method and evidence.

### Model selection for `ask` and `run`

| Mode | Configuration |
| --- | --- |
| `--codex-exec` | Use the signed-in Codex CLI. The model and reasoning effort follow your local Codex settings. |
| `--live` | Use a Chat Completions-compatible API. Set `LLM_MODEL` for the model, `LLM_API_KEY` for remote authentication, and optionally `LLM_BASE_URL` for the server address. |

### Number of LLM calls

Both modes call the model at the same stages. The first call in `ask` processes your notes and attachments. A `run` starts with inputs already saved.

| Input and outcome | `ask` | `run` |
| --- | --- | --- |
| Suggest fields and first experiments from a draft alone | 2 | 1 |
| Update selected candidates in a previous report | — | 1 |
| Generate and review candidates using literature evidence | 3 | 2 |
| Generate no candidates from the literature and skip review | 2 | 1 |

If `ask` needs more information after processing your notes, it stops after one call. Check `manifest.json` in the output directory for the actual number of attempted calls.

### Input and execution options

| Option | Commands | Usage |
| --- | --- | --- |
| `--file FILE` | `ask` | Read UTF-8 research notes. You can also pass the description as a positional argument. If you omit both, the tool reads standard input. |
| `--source FILE` | `ask` | Attach a UTF-8 paper excerpt or research note. Repeat for multiple files. |
| `--corpus WORKSPACE` | `ask` | Reuse a saved collection of sources and their text. |
| `--example` | `ask` | Mark the method and attachments as a fictional example. |
| `--output-dir NEW_DIR` | `ask`, `run` | Save results in a new directory. Required for `run`. The default for `ask` is `runs/ask-TIMESTAMP/`. |
| `--field FIELD` | `ask`, `run`, `search` | Select a field by name or ID. When updating a report, select its existing candidates in that field. Repeat for multiple fields. |
| `--query QUERY` | `ask`, `run`, `search` | Supply search terms for local sources. By default the tool derives terms from the method. For `run`, this applies to input workspaces. |
| `--per-domain COUNT` | `ask`, `run`, `search` | Retrieve up to this many passages per field. Range 1–20, default 3. For `run`, this applies to input workspaces. |
| `--history FILE` | `ask`, `run` | Reuse a decision JSON file for the same method and input type (real research or fictional example). Repeat for multiple files. |
| `--timeout SECONDS` | `ask`, `run` | Set the time limit per model call. Range 1–300 seconds. Defaults to 60 for `--live` and 300 for `--codex-exec`. |
| `--max-output-tokens COUNT` | `ask`, `run` | Set the output token limit per API call with `--live`. Range 1–32,000, default 6,000. |

### Decision options for `decide`

| Option | Required? | Usage |
| --- | --- | --- |
| `--candidate ID` | Yes | Copy the candidate ID from its section in the report. |
| `--status STATUS` | Yes | Choose `accepted`, `deferred`, or `rejected`. |
| `--reason "reason"` | Yes | Explain your decision. |
| `--output FILE` | Yes | Save the decision as JSON. Pass this path to `--history` in a later run. |
| `--outcome "observations"` | No | Record a pilot result. The default is `아직 실험하지 않음` (“experiment not yet run”). |

## Related documentation

These guides are in Korean. [Research notes and source formats](docs/input_format.md) · [Model configuration and run records](docs/llm_pipeline.md) · [How the tool evaluates candidate applications](docs/research_tool_design.md)
