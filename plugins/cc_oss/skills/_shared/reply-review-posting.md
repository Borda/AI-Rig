<!-- file: reply-review-posting.md — consumers: oss skills/review/modes/reply.md (Step 8), oss skills/analyse/modes/reply.md (Step 7, TYPE=pr) -->

# Reply Review Posting

Post the built payload as one GitHub review. Input: `PAYLOAD=<path>` and the PR URL, both printed by the calling step.

`INLINE_OFF=<reason>` → name the reason in the question's Body summary. Printed with `INLINE=0` and `IN_BODY=0` → the reply has no findings, but its text was written for another or an unknown commit and would be attached to the current PR head: say exactly that in the Body summary too. `NOT_POSTED_LINES=<n>` → name it there too (`<n> draft lines not posted`) and in the terminal summary; those lines stay in the draft.

**One approval.** The orchestrator asks and posts, never shepherd. Ask one `gh-api` question (`public-github.md` §gh-api approval), with the payload's full text shown first as that rule requires:

- Writes: `POST pulls/<N>/reviews`; one `COMMENT` review on the PR, neither approving nor requesting changes.
- Body summary: summary gist, number of inline comments, number of findings kept in the body, the `INLINE_OFF` reason when printed, number of draft lines not posted when any.
- Command: `gh api --method POST repos/<owner>/<repo>/pulls/<N>/reviews --input <PAYLOAD> --jq .html_url`, with owner, repo and number from the printed PR URL. Host other than `github.com` → add `--hostname <host>` after `api`.

`Approve` → run exactly that command and give the printed review URL in the terminal summary. Resume with the payload file already on disk → check `gh pr view <N> -R <owner>/<repo> --json reviews` for this review before asking, so it is never posted twice.

`Decline` or no answer → post nothing; report the draft and payload paths. `AskUserQuestion` unavailable → same as `Decline`.

Post failed → report the error text and never re-run the command on your own:

- HTTP 422 naming a comment location, line or path → GitHub refused an inline comment and created nothing. Rebuild once with the block below, then ask one new `gh-api` question for the same command with the rebuilt file.
- Any other failure, a timeout included → the review may exist. Check with `gh pr view <N> -R <owner>/<repo> --json reviews` first, then report what is on the PR; a further attempt needs a new question.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r REPLY_DRAFT < "${TMPDIR:-/tmp}/oss-reply-draft-${CSID}" 2>/dev/null || REPLY_DRAFT=""
REPLY_DRAFT=${REPLY_DRAFT%$_CR}
PAYLOAD="${REPLY_DRAFT%.md}.review.json"
[ -n "$REPLY_DRAFT" ] && [ -s "$PAYLOAD" ] || { echo "! BLOCKED — no refused payload to rebuild"; exit 1; }
HEAD_SHA=$(jq -ber '.commit_id' "$PAYLOAD") || exit 1
python -I "$PLUGIN_ROOT/bin/build_review_payload.py" --no-inline --reply "$REPLY_DRAFT" --head "$HEAD_SHA" --reviewed "$HEAD_SHA" --out "$PAYLOAD" || exit $?  # timeout: 5000
printf 'PAYLOAD=%s\n' "$PAYLOAD"
cat "$PAYLOAD"
```
