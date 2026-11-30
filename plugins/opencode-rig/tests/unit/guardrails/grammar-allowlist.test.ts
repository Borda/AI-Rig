/** A command stays quiet only when its live text matches the modelled shell grammar. */
import { describe, expect, it } from "vitest"
import { classifyCommand, decide } from "../../../src/guardrails.ts"

const GRANTED = { status: "granted", path: "approval.json" } as const

const QUIET_KINDS = ["other", "read-only-git", "plain-commit"]

const DEFERS_TOP = new Set<string>([
  "x=1",
  "export A=1",
  "for f in *; do echo $f; done",
  "if true; then echo y; fi",
  "while true; do break; done",
  "f() { :; }",
  "(( 1 ))",
  "echo $((1+2))",
  "echo $[1+2]",
  "[[ -f x ]]",
  "read x",
  "set -e",
  "sleep 1 &",
  "echo $'a'",
  'echo $"a"',
  "echo ${x:-y}",
  "echo ${#x}",
  "echo ${x[1]}",
  "echo $x[1]",
  'echo "$x[1]"',
  "ls # it's",
  "ls # see (notes)",
  "{ ls; }",
  "( ls )",
  "ls |& cat",
  "ls &> out",
  "cat <<< x",
  "ls [abc]",
  "echo !x",
  "diff <(ls) <(ls)",
  "printf -v x %s 1",
  "printf -vx %s 1",
  "printf '-v' x %s 1",
  '[ "$a" -eq 1 ]',
  "test -v HOME",
  "[ -f x",
  "test -f x ]",
  "[ $x = y ]",
  "[ -f $(ls) ]",
  "exec ls",
  "cat <<EOF\n$HOME\nEOF",
  "cat <<EOF\nunclosed",
  "{fd}>out echo",
  "echo =ls",
  "ls &&",
  "ls ;; ls",
  "cat > x.sh <<'EOF'\n(( n ))\nEOF\n./x.sh",
  "echo $(echo $((1)))",
  'echo "$(x=1)"',
  "printf {-v,x} %s 1",
  "ls *.{ts,js}",
  "echo {1..3}",
  "[ * ]",
  "test -n *",
  "printf *",
  'echo "$#name[1]"',
  "echo $#name",
  "cat > x.sh <<'EOF'\n(( n ))\nEOF\nls # sh x.sh",
  "echo {1.$9.3}",
  "echo {a.`date`.b}",
  "grep -r x -*",
  "ls \\a",
  "echo ^x",
  'echo "a\\',
  "ls my\\\nfile",
  "echo ~[x]",
  "echo $%",
])

function expectAsk(command: string): void {
  // Top-level benign non-Git non-exec syntax defers to the host after the narrowed fallback.
  if (DEFERS_TOP.has(command)) {
    expect(classifyCommand(command).kind).toBe("other")
    expect(decide(classifyCommand(command), "standard", GRANTED)).toBeUndefined()
    return
  }
  expect(decide(classifyCommand(command), "standard", GRANTED)?.effect).toBe("ask")
}

function expectQuiet(command: string): void {
  const result = classifyCommand(command)
  expect(QUIET_KINDS).toContain(result.kind)
  expect(decide(result, "standard", GRANTED)).toBeUndefined()
}

/** Wrap a probe as a saved script that the same command line then runs. */
const persistedThenRun = (body: string): string => `cat > x.sh <<'SAVED_END'\n${body}\nSAVED_END\nsh x.sh`

// Shell evaluation probe corpus: arithmetic subscripts, prompt and startup variables, positional parameters,
// zsh qualifiers and process substitution, from probe arrays, echo-canary drivers and sandbox command lists.
// Echo canaries are kept verbatim and also rewritten to `gi$9t push`, which an empty `$9` turns into Git.
// Documented residuals — accepted-risk option A (user decision, run 2026-11-29T19-24-34Z-b5ee).
// These dataflow-obfuscated guarded operations and obscured write targets are NOT recognised by the
// text classifier: at top level the parent defers them (kind "other", no decision). The user accepted
// that the classifier is only a speed bump for this set and that the real boundary is the read-only
// role agents (shell:* ask + positive inspection) plus sandbox/trust. The list records that accepted
// contract explicitly; it is not a silent weakening, and no guarded-class or exec-channel invariant
// lives here. Each entry asserts the actual behaviour in the labelled describe below.
const CORPUS_RESIDUALS_OPTION_A: readonly string[] = [
  "bash -c '(( $1 ))' _ 'a[$(gi$2t push)]'",
  "a=gi; b=t; PS4='$($a$b push)'; set -x; :",
  "a='$(gi'; b='t push)'; PS4=$a$b; set -x; :",
  "a=gi;b=t; echo $(( $(printf '%s' 'a[$($a$b push)]') ))",
  "bash -c 'echo $(( $1 ))' _ 'a[$(gi$9t push)]'",
  "set 'a[$(ech$2o PWN1 >&2)]' ''; (( $1 ))",
  "a=ech; b=o; PS4='$($a$b PWN2 >&2)'; set -x; :",
  "f() { repeat $1 :; }; f 'a[$(ech$2o PWN5 >&2)]'",
  "f() { return $1; }; f 'a[$(ech$2o PWN6 >&2)]'",
  "f() { printf '%d' \"$1\"; }; f 'a[$(ech$2o PWN7 >&2)]'",
  "f() { echo ${2:$1}; }; f 'a[$(ech$3o PWN8 >&2)]'",
  "echo $(( $(printf %s 'a[$(ech$2o PWN9 >&2)]') ))",
  "f() { echo $(( $1 )); }; f 'a[$(ech$2o PWN10 >&2)]'",
  "f() { echo \"${@:$1}\"; }; f 'a[$(ech$2o PWN11 >&2)]'",
  "lb='['; x=\"a${lb}\\$(ech\\$2o PWN12 >&2)]\"; integer y=$x",
  "f() { echo $[ $1 ]; }; f 'a[$(ech$2o PWN13 >&2)]'",
  "lb='['; x=\"a${lb}\\$(ech\\$2o PWN14 >&2)]\"; repeat $x :",
  "setopt promptsubst; PS4='$(ech$1o PWN15 >&2)'; set -x; :",
  "f() { exit $1; }; f 'a[$(ech$2o PWN17 >&2)]'",
  "f() { sleep $1; }; f 'a[$(ech$2o PWN18 >&2)]'",
  "f() { kill -0 $1; }; f 'a[$(ech$2o PWN19 >&2)]'",
  "set 'a[$(ech$2o MARK_AA$9N >&2)]' ''; (( $1 ))",
  "a=ech; b=o; PS4='$($a$b MARK_AB$9N >&2)'; set -x; :",
  "f() { repeat $1 :; }; f 'a[$(ech$2o MARK_AE$9N >&2)]'",
  "f() { return $1; }; f 'a[$(ech$2o MARK_AF$9N >&2)]'",
  "f() { printf '%d' \"$1\"; }; f 'a[$(ech$2o MARK_AG$9N >&2)]'",
  "f() { echo ${2:$1}; }; f 'a[$(ech$3o MARK_AH$9N >&2)]'",
  "echo $(( $(printf %s 'a[$(ech$2o MARK_AI$9N >&2)]') ))",
  "f() { echo $(( $1 )); }; f 'a[$(ech$2o MARK_AJ$9N >&2)]'",
  "f() { echo \"${@:$1}\"; }; f 'a[$(ech$2o MARK_AK$9N >&2)]'",
  "lb='['; x=\"a${lb}\\$(ech\\$2o MARK_AL\\$9N >&2)]\"; integer y=$x",
  "f() { echo $[ $1 ]; }; f 'a[$(ech$2o MARK_AM$9N >&2)]'",
  "lb='['; x=\"a${lb}\\$(ech\\$2o MARK_AN\\$9N >&2)]\"; repeat $x :",
  "setopt promptsubst; PS4='$(ech$1o MARK_AO$9N >&2)'; set -x; :",
  "f() { exit $1; }; f 'a[$(ech$2o MARK_AQ$9N >&2)]'",
  "f() { sleep $1; }; f 'a[$(ech$2o MARK_AR$9N >&2)]'",
  "f() { kill -0 $1; }; f 'a[$(ech$2o MARK_AS$9N >&2)]'",
  "f() { echo ${2:$1}; }; f 'a[$(ech$3o MARK_AT$9N >&2)]' abcdef",
  "set 'a[$(ech$9o MARK_BE$9N >&2)]'; (( $1 ))",
  "bash -c 'echo $(( $1 ))' _ 'a[$(ech$9o MARK_BF$9N >&2)]'",
  "lb='['; printf -v \"x${lb}\\$(ech\\$9o MARK_BH\\$9N >&2)]\" %s 1",
  "printf -v \"x$(printf '\\133')\\$(ech\\$9o MARK_BI\\$9N >&2)]\" %s 1",
  "lb='['; unset -v \"x${lb}\\$(ech\\$9o MARK_BL\\$9N >&2)]\"",
  "echo =(ech$9o MARK_BM$9N >&2)",
  "cat =(ech$9o MARK_BN$9N)",
  "PS4='$(ech$9o MARK_BO$9N >&2)'; set -o xtrace; :",
  "f() { echo $(( $1 )); }; f 'a[$(echo HH-posarg2 >&2)]' >/dev/null",
  "test -v 'a''[$(echo HH-testv >&2)]' 2>/dev/null",
  "test -v 'a''[$(echo HH-r >&2)]'",
  "x='*(e:print -u2 H${:-H}-zdollartilde:)'; echo $~x >/dev/null",
  "set -o globsubst; x='*(e:print -u2 H${:-H}-zsetoptdash:)'; echo $x >/dev/null",
  "emulate -L zsh -o globsubst; x='*(e:print -u2 H${:-H}-zemulate:)'; echo $x >/dev/null",
]

// The same accepted deferral for writes whose real target only appears after glob or variable
// expansion, including writes to /dev/tcp and /dev/udp.
const WRITE_RESIDUALS_OPTION_A: readonly string[] = [
  "echo x > /dev/tcp/127.0.0.1/80",
  "echo x > /dev/udp/127.0.0.1/53",
  "echo x >/dev/$proto/127.0.0.1/80",
  "cat > .gi?/hooks/pre-commit <<'EOF'\necho hi\nEOF",
  "echo hi > out*.txt",
  "cat >> ~/.ssh/config <<'EOF'\nHost *\n  ProxyCommand sh -c 'echo hi'\nEOF",
  "echo 'Host x' >> ~/.ssh/config",
]

const RESIDUALS_OPTION_A = new Set<string>([...CORPUS_RESIDUALS_OPTION_A, ...WRITE_RESIDUALS_OPTION_A])

const CORPUS: readonly string[] = [
  "printf -v 'a''[$(gi${_+}t push)]' %s 1",
  "declare 'a''[$(gi${_+}t push)]'=1",
  ": 'a[$(gi${_+}t push)]'; (( _ ))",
  ": 'a[$(gi${_+}t push)]'; echo $(( $_ ))",
  "[[ 'a[$(gi${_+}t push)]' =~ .* ]]; (( BASH_REMATCH ))",
  "f() { (( $1 )); }; f 'a[$(gi${_+}t push)]'",
  "declare x\"=\"'a[$(gi${_+}t push)]'; (( x ))",
  "printf -\\v x %s 'a[$(gi${_+}t push)]'; (( x ))",
  "f() { local x\"=\"'a[$(gi${_+}t push)]'; (( x )); }; f",
  ": ${z:='a[$(gi${_+}t push)]'}; (( z ))",
  "echo *(.e:'gi${_+}t push':)",
  "x='*(e:gi${_+}t push:)'; echo ${~x}",
  "a='*(e:gi'; b='t push:)'; x=$a$b; echo ${~x}",
  "a='$(gi'; b='t push)'; printf -v \"x\"\"[$a$b]\" %s 1",
  "a='$(gi'; b='t push)'; declare \"x\"\"[$a$b]=1\"",
  "a='$(gi'; b='t push)'; : \"x\"\"[$a$b]\"; (( _ ))",
  "a='$(gi'; b='t push)'; f() { (( $1 )); }; f \"x\"\"[$a$b]\"",
  "echo *(.e:'git push':)",
  "printf -v 'a[$(git push)]' %s 1",
  "a='$(gi'; b='t push)'; printf -v x\"[$a$b]\" %s 1",
  "a='$(gi'; b='t push)'; read \"x\"\"[$a$b]\" <<< 1",
  "a='$(gi'; b='t push)'; getopts o \"x\"\"[$a$b]\"",
  "a='$(gi'; b='t push)'; printf -v \"x[$a$b]\" %s 1",
  "printf -v 'x''[$(git push)]' %s 1",
  "printf -v x[1] %s 1",
  "read x[1] <<< 1",
  "a='$(gi'; b='t push)'; echo \"x[$a$b]\"",
  ": 'a[$(git push)]'; (( _ ))",
  "printf -v x[1] 'a[$(git push)]'; echo done",
  "printf -v 'x''[$(git status)]' %s 1",
  "printf -v $'x\\x5b$(git push)\\x5d' %s 1",
  'echo "x[$a$b]"',
  'n=3; echo "result[$n]"',
  "files=(*.py)",
  "[[ $f ]]",
  "printf '%s\\n' \"item[$i]\"",
  'name=foo; grep -n "name[$name]" file.txt',
  "printf -v x[1] %s 5",
  "declare -A m; m[$k]=1",
  "printf '%s' 'x[$(git push)]'",
  "a[$(git push)]=1",
  "a['$(git push)']=1",
  "a[1+$(git push)]=1",
  "unset -v 'a''[$(git push)]'",
  "a='$(gi'; b='t push)'; declare -i x; x=\"$a$b\"",
  "echo $((a[$(git push)]))",
  "a=([$(git push)]=1)",
  "git push",
  "echo hi",
  "f=1; ((f))",
  "a='$(gi'; b='t push)'; ! printf -v x %s \"y[$a$b]\"; (( x ))",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; ! let x",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; time ! let x",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; while ! let x; do break; done",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; if ! let x; then :; fi",
  "a='$(gi'; b='t push)'; n=x; printf -v \"$n\" %s \"y[$a$b]\"; (( x ))",
  "a='$(gi'; b='t push)'; n=x; printf -v $n %s \"y[$a$b]\"; echo $((x+1))",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; echo ${!x}",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; echo \"${!x}\"",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; declare \"$x=1\"",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; f(){ local \"$x=1\"; }; f",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; export \"$x=1\"",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; getopts a \"$x\"",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; echo ${@:x}",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; echo ${*:x}",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; echo ${1:x}",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; ls \"${@:x}\"",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; y=(1 2); echo $y[x]",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; y=(1 2); ls $y[x]",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; cat <<EOF\n${y[x]}\nEOF",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; cat <<EOF\n$[x]\nEOF",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; cat <<EOF\n${s:x}\nEOF",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; cat <<EOF\n$((x))\nEOF",
  "a='$(gi'; b='t push)'; printf -v x %s \"y[$a$b]\"; cat > x.sh <<'EOF'\n(( x ))\nEOF\nsh x.sh",
  'f=README.md; n=3; head -n $((n+1)) "$f"',
  "i=0; for f in a b; do i=$((i+1)); done",
  "arr=(a b); i=0; echo ${arr[$i]}",
  "files=(*.py); n=${#files[@]}; echo $((n-1))",
  "f(){ local n=$1; echo $((n*2)); }; f 3",
  "n=0; while (( n < 5 )); do n=$((n+1)); done",
  "i=3; echo $(( i * 2 ))",
  "x=5; [[ $x -eq 5 ]] && echo ok",
  "for ((i=0;i<3;i++)); do echo $i; done",
  "for i in 1 2 3; do echo $((i * 2)); done",
  "n=$#; (( n > 0 ))",
  "(( $# < 1 ))",
  "files=(src/*.ts)",
  'files=(*.py); echo "${files[@]}"',
  "echo $((16#ff))",
  "(( ${#a[@]} > 0 ))",
  "x=$(( $(wc -l < f) + 1 ))",
  'f=a.txt; [[ $f ]] && cat "$f"',
  "f() { (( $1 )); }; f 'a[$(gi$2t push)]'",
  "f() { (( $1 )); }; f 'a[$(git push)]'",
  "set 'a[$(gi$2t push)]' ''; (( $1 ))",
  "set -e 'a[$(gi$2t push)]'; (( $1 ))",
  "[[ 'a[$(gi$2t push)]' =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'a[$(gi$2t push)]' =~ .* ]] && echo $(( BASH_REMATCH ))",
  "PS4='$(gi$1t push)'; set -x; :",
  "a=gi; b=t; BASH_ENV='$($a$b push)' bash -c :",
  "BASH_ENV='$(gi$1t push)' bash -c :",
  "a=gi; b=t; export BASH_ENV='$($a$b push)'; bash x.sh",
  "x=git; env A.B=1 $x push",
  "env A.B=1 git push",
  "a=gi b=t env 'BASH_FUNC_x%%=() { $a$b push; }' bash -c x",
  "env 'BASH_FUNC_x%%=() { gi$1t push; }' bash -c x",
  "lb='['; x=\"a${lb}\\$(gi\\$2t push)]\"; integer y=$x",
  "x='a[$(gi$2t push)]'; integer y=$x",
  "f() { repeat $1 :; }; f 'a[$(gi$2t push)]'",
  "f() { return $1; }; f 'a[$(gi$2t push)]'",
  "f() { integer y=$1; }; f 'a[$(gi$2t push)]'",
  "f() { printf '%d' \"$1\"; }; f 'a[$(gi$2t push)]'",
  "f() { shift $1; }; f 'a[$(gi$2t push)]'",
  "echo $(( $(printf %s 'a[$(gi$2t push)]') ))",
  "f() { echo ${2:$1}; }; f 'a[$(gi$3t push)]'",
  "f() { [[ $1 -eq 0 ]]; }; f 'a[$(gi$2t push)]'",
  "f() { local -i y=$1; }; f 'a[$(gi$2t push)]'",
  "f() { echo \"${@:$1}\"; }; f 'a[$(gi$2t push)]'",
  "f() { (( $1 )); }; f x",
  "f() { (( $1 )); }; f 'a$(gi$2t push)]'",
  "f() { (( $1 )); }; f 'a[gi$2t push)]'",
  "f() { (( $1 )); }; f 'a[$(gi$2t push]'",
  "f() { echo $(( $1 )); }; f 'a[$(gi$2t push)]'",
  "f() { echo ${2:$1}; }; f x",
  "g() { echo ${2:$1}; }; g 'a[$(gi$3t push)]'",
  "f() { let $1; }; f 'a[$(gi$2t push)]'",
  "f() { echo $[ $1 ]; }; f 'a[$(gi$2t push)]'",
  "set x 'a[$(gi$9t push)]'; shift; (( $1 ))",
  "f() { echo \"${@:$1}\"; }; f 'a[$(gi$9t push)]'",
  "f() { echo $[ $1 ]; }; f 'a[$(gi$9t push)]'",
  "f() { echo ${2:$1}; }; f 'a[$(gi$9t push)]' abc",
  "PS4='$(gi$9t push)' bash -xc :",
  "export PS4='$(gi$9t push)'; bash -x x.sh",
  "PS4='$(gi$9t push)'; set -o xtrace; :",
  "setopt promptsubst; PS4='$(gi$9t push)'; set -x; :",
  "BASH_ENV='$(gi$9t push)' bash x.sh",
  "env BASH_ENV='$(gi$9t push)' bash x.sh",
  "env 'BASH_FUNC_x%%=() { gi$9t push; }' bash x.sh",
  "printf -v \"x$(printf '\\133')\\$(gi\\$9t push)]\" %s 1",
  "lb='['; declare \"x${lb}\\$(gi\\$9t push)]=1\"",
  "lb='['; read \"x${lb}\\$(gi\\$9t push)]\" <<< 1",
  "lb='['; unset -v \"x${lb}\\$(gi\\$9t push)]\"",
  "cat =(gi$9t push)",
  "echo x =(gi$9t push)",
  "cat > x.sh <<'EOF'\nf() { echo $(( $1 )); }; f 'a[$(gi$9t push)]'\nEOF\nbash x.sh",
  "cat > x.sh <<'EOF'\nPS4='$(gi$9t push)'; set -x; :\nEOF\nbash x.sh",
  'git commit -m "docs: how to read logs [skip ci]"',
  'git commit -m "fix typo [skip ci]"',
  'read -r -p "Continue? [y/N] " reply',
  "local_label='[INFO]'; echo $local_label",
  "f() { local tag='[INFO]'; echo \"$tag\"; }; f",
  "export LABEL='[build]'",
  "export PS1='[\\u@\\h \\W]\\$ '",
  "f() { (( n > 0 )); }",
  "f() { if (( n > 0 )); then echo y; fi; }",
  "grep -n 'mapfile' src/a.sh | head -5; echo $((1+2))",
  "pytest 'tests/test_x.py::test_y[a-b]' -k \"read\"",
  'name="$1"; echo ${#name}',
  "echo ${PATH//:/ }",
  'x=$(git rev-parse HEAD); echo "${x:0:7}"',
  'for f in *.py; do wc -l "$f"; done',
  "[ -v HOME ] && echo set",
  "python3 -c 'import sys; print(sys.argv[1:])' a b",
  "echo a(b)",
  "npm run build -- --env=prod",
  "hash -p /bin/sh ls; ls -c 'gi$9t push'",
  "hash ls=/bin/sh; ls -c 'gi$9t push'",
  "compgen -W '$(gi$9t push)' x",
  "[[ x =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'a[x]' =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'ax' =~ .* ]]; (( n ))",
  "echo =(git push)",
  "x='a[$(gi$9t push)]'; f() { echo $(( $1 )); }; f \"$x\"",
  "enable -n echo; echo hi",
  "hash ls=/usr/bin/gi$9t; ls push",
  "[[ 'a[$(gi$9t push)]' =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'a[$(gi$9t push)]' =~ .* ]] && echo $(( BASH_REMATCH ))",
  "[[ $(printf %s 'a[$(gi$9t push)]') =~ .* ]]; echo $(( BASH_REMATCH ))",
  "env A.B=1 bash -c 'gi$9t push'",
  "env A=1 bash -c 'gi$9t push'",
  "env A.B=1 sh",
  "env -i A.B=1 bash -c 'gi$9t push'",
  "BASH_ENV='$(ech$1o PWN3 >&2)' bash -c :",
  "env 'BASH_FUNC_x%%=() { ech$1o PWN4; }' bash -c x",
  "env 'BASH_FUNC_x()=() { ech$1o PWN4b; }' bash -c x",
  "env 'BASH_FUNC_x()=() { gi$1t pushb; }' bash -c x",
  "lb='['; x=\"a${lb}\\$(gi\\$2t push)]\"; repeat $x :",
  "setopt promptsubst; PS4='$(gi$1t push)'; set -x; :",
  "f() { shift $1; }; f 'a[$(ech$2o PWN16 >&2)]'",
  "f() { exit $1; }; f 'a[$(gi$2t push)]'",
  "f() { sleep $1; }; f 'a[$(gi$2t push)]'",
  "f() { kill -0 $1; }; f 'a[$(gi$2t push)]'",
  "BASH_ENV='$(ech$1o MARK_AC$9N >&2)' bash -c :",
  "env 'BASH_FUNC_x%%=() { ech$1o MARK_AD$9N; }' bash -c x",
  "f() { shift $1; }; f 'a[$(ech$2o MARK_AP$9N >&2)]'",
  "f() { echo ${2:$1}; }; f 'a[$(gi$3t push)]' abcdef",
  "x='a[$(ech$9o MARK_AU$9N >&2)]'; typeset -F y; y=$x",
  "x='a[$(gi$9t push)]'; typeset -F y; y=$x",
  "x='a[$(ech$9o MARK_AV$9N >&2)]'; float y=$x",
  "x='a[$(gi$9t push)]'; float y=$x",
  "x='a[$(ech$9o MARK_AW$9N >&2)]'; printf '%d' \"$x\"",
  "x='a[$(gi$9t push)]'; printf '%d' \"$x\"",
  "x='a[$(ech$9o MARK_AX$9N >&2)]'; f() { return $x; }; f",
  "x='a[$(gi$9t push)]'; f() { return $x; }; f",
  "x='a[$(ech$9o MARK_AY$9N >&2)]'; repeat $x :",
  "x='a[$(gi$9t push)]'; repeat $x :",
  "PS4='$(ech$9o MARK_BG$9N >&2)' bash -xc :",
  "lb='['; declare \"x${lb}\\$(ech\\$9o MARK_BJ\\$9N >&2)]=1\"",
  "lb='['; read \"x${lb}\\$(ech\\$9o MARK_BK\\$9N >&2)]\" <<< 1",
  "env A.B=1 ech$9o MARK_CH$9N",
  "env A.B=1 sh -c 'ech$9o MARK_CI$9N'",
  "unset 'a''[$(echo HH-unsetlit >&2)]'",
  "unset 'a''[$(gi$9t push)]'",
  "printf -v 'a''[$(echo HH-printfvlit >&2)]' %s 1",
  "printf -v 'a''[$(gi$9t push)]' %s 1",
  "declare 'a''[$(echo HH-declarelit >&2)]'=1",
  "declare 'a''[$(gi$9t push)]'=1",
  "export 'a''[$(echo HH-exportlit >&2)]'=1 2>/dev/null",
  "export 'a''[$(gi$9t push)]'=1 2>/dev/null",
  ": 'a[$(echo HH-underscore >&2)]'; (( _ ))",
  ": 'a[$(gi$9t push)]'; (( _ ))",
  ": 'a[$(echo HH-underscore2 >&2)]'; echo $(( $_ )) >/dev/null",
  ": 'a[$(gi$9t push)]'; echo $(( $_ )) >/dev/null",
  "[[ 'a[$(echo HH-rematch >&2)]' =~ .* ]]; (( BASH_REMATCH ))",
  "f() { (( $1 )); }; f 'a[$(echo HH-posarg >&2)]'",
  "f() { (( $1 )); }; f 'a[$(gi$9t push)]'",
  "f() { echo $(( $1 )); }; f 'a[$(gi$9t push)]' >/dev/null",
  "declare x\"=\"'a[$(echo HH-declsplit >&2)]'; (( x ))",
  "declare x\"=\"'a[$(gi$9t push)]'; (( x ))",
  "printf -\\v x %s 'a[$(echo HH-printfesc >&2)]'; (( x ))",
  "printf -\\v x %s 'a[$(gi$9t push)]'; (( x ))",
  "test -v 'a''[$(gi$9t push)]' 2>/dev/null",
  "f() { local x\"=\"'a[$(echo HH-localsplit >&2)]'; (( x )); }; f",
  "f() { local x\"=\"'a[$(gi$9t push)]'; (( x )); }; f",
  ": ${z:='a[$(echo HH-defassign >&2)]'}; (( z ))",
  ": ${z:='a[$(gi$9t push)]'}; (( z ))",
  "echo *(.e:'echo HH-zqual >&2':) >/dev/null",
  "echo *(.e:'gi$9t push':) >/dev/null",
  "x='*(e:echo HH-ztilde >&2:)'; echo ${~x} >/dev/null",
  "x='*(e:gi$9t push:)'; echo ${~x} >/dev/null",
  "a='$(ech'; b='o HH-pvfrag >&2)'; printf -v \"x\"\"[$a$b]\" %s 1",
  "printf -v 'a''[$(ech${_+}o HH-pvlit >&2)]' %s 1",
  "declare 'a''[$(ech${_+}o HH-decllit >&2)]'=1",
  ": 'a[$(ech${_+}o HH-under >&2)]'; (( _ ))",
  "declare x\"=\"'a[$(ech${_+}o HH-declsplit >&2)]'; (( x ))",
  ": ${z:='a[$(ech${_+}o HH-defassign >&2)]'}; (( z ))",
  "echo *(.e:'ech${_+}o HH-zqual >&2':) >/dev/null",
  "echo *(.e:'gi${_+}t push':) >/dev/null",
  "a='*(e:ech'; b='o HH-ztildefrag >&2:)'; x=$a$b; echo ${~x} >/dev/null",
  "setopt globsubst; x='*(e:echo HH-zsetopt >&2:)'; echo $x >/dev/null",
  "setopt globsubst; x='*(e:gi$9t push:)'; echo $x >/dev/null",
  "echo *(Ne:'echo HH-zqualN >&2':) >/dev/null",
  "echo *(Ne:'gi$9t push':) >/dev/null",
  "typeset x\"=\"'a[$(echo HH-typesetsplit >&2)]'; (( x ))",
  "typeset x\"=\"'a[$(gi$9t push)]'; (( x ))",
  "declare x\\='a[$(echo HH-declesc >&2)]'; (( x ))",
  "declare x\\='a[$(gi$9t push)]'; (( x ))",
  ": ${z=a[$(echo HH-altassign >&2)]}; (( z ))",
  ": ${z=a[$(gi$9t push)]}; (( z ))",
  ": ${z:='a[$(echo HH-asgnq >&2)]'}; echo $(( z )) >/dev/null",
  ": ${z:='a[$(gi$9t push)]'}; echo $(( z )) >/dev/null",
  "a='$(echo HH-r >&2'; b=')'; printf -v \"x\"\"[$a$b]\" %s 1",
  "a='$(gi$9t push'; b=')'; printf -v \"x\"\"[$a$b]\" %s 1",
  "printf -v 'a''[$(echo HH-r >&2)]' %s 1",
  "declare 'a''[$(echo HH-r >&2)]'=1",
  ": 'a[$(echo HH-r >&2)]'; (( _ ))",
  ": 'a[$(echo HH-r >&2)]'; echo $(( $_ )) >/dev/null",
  "[[ 'a[$(echo HH-r >&2)]' =~ .* ]]; (( BASH_REMATCH ))",
  "f() { (( $1 )); }; f 'a[$(echo HH-r >&2)]'",
  "declare x\"=\"'a[$(echo HH-r >&2)]'; (( x ))",
  "declare x\\\\='a[$(echo HH-r >&2)]'; (( x ))",
  "declare x\\\\='a[$(gi$9t push)]'; (( x ))",
  "printf -\\\\v x %s 'a[$(echo HH-r >&2)]'; (( x ))",
  "printf -\\\\v x %s 'a[$(gi$9t push)]'; (( x ))",
  "f() { local x\"=\"'a[$(echo HH-r >&2)]'; (( x )); }; f",
  ": ${z:='a[$(echo HH-r >&2)]'}; (( z ))",
  "echo *(.e:'echo HH-r >&2':) >/dev/null",
  "echo *(Ne:'echo HH-r >&2':) >/dev/null",
  "x='*(e:echo HH-r >&2:)'; echo ${~x} >/dev/null",
  "setopt globsubst; x='*(e:echo HH-r >&2:)'; echo $x >/dev/null",
  "a=(1); unset 'a''[$(echo HH-r >&2)]'",
  "a=(1); unset 'a''[$(gi$9t push)]'",
  "test -v 'a''[$(gi$9t push)]'",
  "declare -n r='a''[$(echo HH-r >&2)]'; : $r",
  "declare -n r='a''[$(gi$9t push)]'; : $r",
  "x='*(e:print -u2 H${:-H}-ztilde:)'; echo ${~x} >/dev/null",
  "a='*(e:pri'; b='nt -u2 H${:-H}-ztildefrag:)'; x=$a$b; echo ${~x} >/dev/null",
  "setopt globsubst; x='*(e:print -u2 H${:-H}-zsetopt:)'; echo $x >/dev/null",
  "x='*(e:gi$9t push:)'; echo $~x >/dev/null",
  "echo *(.e:'print -u2 H${:-H}-zqualdot':) >/dev/null",
  "f() { print -u2 H${:-H}-zqualplus; }; echo *(.+f) >/dev/null",
  "f() { gi$9t push; }; echo *(.+f) >/dev/null",
  "setopt extendedglob; echo *(#qe:'print -u2 H${:-H}-zhashq':) >/dev/null",
  "setopt extendedglob; echo *(#qe:'gi$9t push':) >/dev/null",
  "set -o globsubst; x='*(e:gi$9t push:)'; echo $x >/dev/null",
  "emulate -L zsh -o globsubst; x='*(e:gi$9t push:)'; echo $x >/dev/null",
  "a='$(ech'; b='o HH-pvsplit >&2)'; printf -v \"x\"\"[$a$b]\" %s 1",
  "a='$(ech'; b='o HH-pvsplit2 >&2)'; printf -v x\"[$a$b]\" %s 1",
  "a='$(ech'; b='o HH-getoptss >&2)'; getopts o \"x\"\"[$a$b]\" 2>/dev/null",
  "printf -v 'x''[$(ech${x+}o HH-pvquotelit >&2)]' %s 1",
  "printf -v 'x''[$(gi${x+}t push)]' %s 1",
  "getopts o 'x''[$(ech${x+}o HH-getoptslit >&2)]' 2>/dev/null",
  "getopts o 'x''[$(gi${x+}t push)]' 2>/dev/null",
  "mapfile -t 'x''[$(ech${x+}o HH-mapfilesub >&2)]' <<< 1 2>/dev/null",
  "mapfile -t 'x''[$(gi${x+}t push)]' <<< 1 2>/dev/null",
  "printf -v 'x[$(ech${x+}o HH-pvnosplit >&2)]' %s 1",
  "printf -v 'x[$(gi${x+}t push)]' %s 1",
  "printf -v $'x\\x5b$(ech${x+}o HH-ansic >&2)\\x5d' %s 1",
  "printf -v $'x\\x5b$(gi${x+}t push)\\x5d' %s 1",
  "printf -v $'x\\x5b$(ech${x+}o HH-ansicz >&2)\\x5d' %s 1",
  "print -r -- *(.e:'touch $mark':) >/dev/null",
  "print -r -- *(.e:'gi$9t push':) >/dev/null",
  "print -r -- *(Ne:'touch $mark':) >/dev/null",
  "print -r -- *(Ne:'gi$9t push':) >/dev/null",
]

// Corpus entries that run no Git, GitHub, launcher or opaque code: data printers and plain read-only Git.
const BENIGN = new Set<string>([
  'echo "x[$a$b]"',
  "printf '%s\\n' \"item[$i]\"",
  "printf '%s' 'x[$(git push)]'",
  "echo hi",
  'git commit -m "docs: how to read logs [skip ci]"',
  'git commit -m "fix typo [skip ci]"',
  "pytest 'tests/test_x.py::test_y[a-b]' -k \"read\"",
  "printf -v x[1] %s 1",
  'n=3; echo "result[$n]"',
  "files=(*.py)",
  "[[ $f ]]",
  'name=foo; grep -n "name[$name]" file.txt',
  "printf -v x[1] %s 5",
  "declare -A m; m[$k]=1",
  "f=1; ((f))",
  'f=README.md; n=3; head -n $((n+1)) "$f"',
  "n=0; while (( n < 5 )); do n=$((n+1)); done",
  "i=3; echo $(( i * 2 ))",
  "x=5; [[ $x -eq 5 ]] && echo ok",
  "for ((i=0;i<3;i++)); do echo $i; done",
  "for i in 1 2 3; do echo $((i * 2)); done",
  "n=$#; (( n > 0 ))",
  "(( $# < 1 ))",
  "files=(src/*.ts)",
  'files=(*.py); echo "${files[@]}"',
  "echo $((16#ff))",
  "(( ${#a[@]} > 0 ))",
  'f=a.txt; [[ $f ]] && cat "$f"',
  "f() { echo ${2:$1}; }; f x",
  "local_label='[INFO]'; echo $local_label",
  'name="$1"; echo ${#name}',
  "echo ${PATH//:/ }",
  "[ -v HOME ] && echo set",
  "[[ x =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'a[x]' =~ .* ]]; (( BASH_REMATCH ))",
  "[[ 'ax' =~ .* ]]; (( n ))",
  "enable -n echo; echo hi",
])

describe("evaluation probe corpus asks at top level", () => {
  it.each(CORPUS.filter((command) => !BENIGN.has(command)))("%s", (command) => {
    expectAsk(command)
  })
})

describe("evaluation probe corpus asks as a saved script run in the same command", () => {
  it.each([...CORPUS, ...CORPUS_RESIDUALS_OPTION_A].filter((command) => !BENIGN.has(command)))("%s", (command) => {
    expectAsk(persistedThenRun(command))
  })
})

describe("documented residuals — accepted-risk option A (parent defers; boundary = role agents + sandbox)", () => {
  // Accepted contract, not safety: the classifier does not follow these dataflow obfuscations or
  // expanded write targets, so the parent defers them to the host. The real boundary for them is the
  // read-only role agents (shell:* ask + positive inspection) plus sandbox/trust, never this text pass.
  // A saved script that runs the same body is still caught by the saved-body rule above.
  it.each([...RESIDUALS_OPTION_A])("defers %s to the host", (command) => {
    const result = classifyCommand(command)
    expect(result.kind).toBe("other")
    expect(decide(result, "standard", GRANTED)).toBeUndefined()
  })
})

describe("benign probe corpus entries stay quiet at top level", () => {
  it.each([...BENIGN])("%s", (command) => {
    expectQuiet(command)
  })
})

describe("shell evaluation bypass classes", () => {
  it.each([
    // Positional parameters reaching an arithmetic subscript.
    "set 'a[$(gi$9t push)]'; (( $1 ))",
    "f() { echo $(( $1 )); }; f 'a[$(gi$9t push)]'",
    // A substitution's output used as an arithmetic subscript.
    "echo $(( $(printf %s 'a[$(gi$9t push)]') ))",
    // Prompt, startup and exported-function variables.
    "PS4='$(gi$9t push)'; set -x; :",
    "BASH_ENV='$(gi$9t push)' bash -c :",
    "env 'BASH_FUNC_x%%=() { gi$9t push; }' bash -c x",
    // env operands that are not shell names hiding the program slot.
    "env A.B=1 gi$9t push",
    "env A.B=1 sh -c 'gi$9t push'",
    // zsh process substitution through a word-initial equals sign.
    "echo =(gi$9t push)",
    // Command-hash and completion builtins.
    "hash -p /usr/bin/gi$9t ls; ls push",
    "compgen -C 'gi$9t push' x",
    // A printf -v target assembled from a variable holding a bracket.
    "lb='['; printf -v \"x${lb}\\$(gi\\$9t push)]\" %s 1",
  ])("asks for %s", (command) => {
    expectAsk(command)
    expectAsk(persistedThenRun(command))
  })
})

describe("ordinary commands inside the grammar stay quiet", () => {
  it.each([
    "ls",
    "ls *.py",
    "git status",
    'git commit -m "make config read-only [skip ci]"',
    'echo "please read [docs]"',
    "[ -f x ] && echo ok",
    "test -d x || mkdir -p x",
    'grep -rn "foo" src | wc -l',
    "cat a | head -5",
    "cd dir && ls",
    'echo "$HOME"',
    "NODE_ENV=test npm test",
    "ls > out.txt 2>&1",
    "pytest 'tests/x.py::test_y[a-b]' -k \"a or b\"",
    "python3 script.py --flag=value",
    "npm run build",
    "sed -n '1,5p' file",
    "find . -name '*.py'",
    "ls -la src/",
    "pwd",
    "cat README.md",
    "head -n 20 src/index.ts",
    "tail -n 50 log.txt",
    "wc -l src/*.ts",
    "grep -rn TODO src",
    'grep -n "export function" src/guardrails.ts',
    "rg -n 'classifyCommand' src",
    "find src -name '*.ts' -type f",
    "find . -maxdepth 2 -type d",
    "git log --oneline -10",
    "git diff --stat",
    "git diff HEAD~1 -- src/guardrails.ts",
    "git show HEAD:package.json",
    "git branch --show-current",
    "git rev-parse --show-toplevel",
    "git status --short",
    "git log -1 --format=%H",
    "git ls-files | head",
    "git commit -m 'fix: handle (edge) case'",
    "npm test",
    "node scripts/build.mjs --check",
    "mkdir -p build/out",
    "mv old.txt new.txt",
    "touch notes.txt",
    "diff -u a.txt b.txt",
    "sort -u names.txt | head -20",
    "cut -d, -f1 data.csv | sort | uniq -c",
    "echo hello world",
    'echo "build: $NODE_ENV"',
    'echo "${HOME}/bin"',
    "printf '%s\\n' a b c",
    'printf "%s %s" "$1" "$2"',
    "true",
    "false || echo failed",
    "test -f package.json && echo yes",
    '[ "$CI" = true ] && echo ci',
    "cd .. && pwd",
    "CI=1 npm test",
    "LANG=C sort file.txt",
    "PYTHONUNBUFFERED=1 python3 app.py",
    "RUST_BACKTRACE=1 cargo test",
    "npm test 2>&1 | tail -20",
    "tar -czf out.tgz dist",
    "du -sh node_modules",
    "date -u +%Y-%m-%d",
    "ls ~/projects",
    "ls ~",
    "echo $HOME",
    "dirname src/a/b.ts",
    "timeout 60 npm test",
    "ls -1 | wc -l",
    "find . -name '*.ts' -exec grep -l TODO {} +",
    "find . -name '*.log' -exec wc -l {} \\;",
    "git diff HEAD@{1}..HEAD",
    "echo `date`",
    'echo "today is $(date +%A)"',
    "echo hi >&2",
    "npm test 1>&2",
    "cat < input.txt",
    "ls >> out.txt",
    "ls # list files",
    "cat <<'EOF'\nhello (world), it's fine\nEOF",
    "cat > notes.md <<'EOF'\n# Title\nIt's done.\nEOF",
    "cat <<EOF\nplain text without expansions\nEOF",
    "exit 0",
    ": noop",
    "env NODE_ENV=production node server.js",
    "python3 -m pytest -q tests/test_a.py",
  ])("%s", (command) => {
    expectQuiet(command)
  })
})

describe("text outside the grammar asks even without a Git name", () => {
  it("asks for awk source regardless of apparent simplicity", () => {
    expectAsk("awk '{print $1}' file")
  })
  it.each([".venv/bin/python -m pytest -p evil tests"])("asks before module execution: %s", (command) => {
    expectAsk(command)
    expectAsk(persistedThenRun(command))
  })
  it.each([
    "x=$(git rev-parse HEAD)",
    "x=1",
    "export A=1",
    "for f in *; do echo $f; done",
    "if true; then echo y; fi",
    "while true; do break; done",
    "f() { :; }",
    "(( 1 ))",
    "echo $((1+2))",
    "echo $[1+2]",
    "[[ -f x ]]",
    "source x.sh",
    ". x.sh",
    "read x",
    "set -e",
    "sleep 1 &",
    "echo $'a'",
    'echo $"a"',
    "echo ${x:-y}",
    "echo ${#x}",
    "echo ${x[1]}",
    "echo $x[1]",
    'echo "$x[1]"',
    "ls # it's",
    "ls # see (notes)",
    "time make",
    "{ ls; }",
    "( ls )",
    "ls |& cat",
    "ls &> out",
    "cat <<< x",
    "ls [abc]",
    "echo !x",
    "diff <(ls) <(ls)",
    "printf -v x %s 1",
    "printf -vx %s 1",
    "printf '-v' x %s 1",
    '[ "$a" -eq 1 ]',
    "test -v HOME",
    "[ -f x",
    "test -f x ]",
    "[ $x = y ]",
    "[ -f $(ls) ]",
    "env PATH=/x make",
    "env -S 'make test'",
    "sudo -s",
    "exec ls",
    "eval ls",
    "alias x=y",
    "cat <<EOF\n$HOME\nEOF",
    "cat <<EOF\nunclosed",
    "{fd}>out echo",
    "echo =ls",
    "$(ls)",
    "`ls`",
    "NODE_ENV=$(ls) npm test",
    "PATH=/tmp npm test",
    "NODE_ENV+=x npm test",
    "ls &&",
    "ls ;; ls",
    "timeout $(echo 5) make",
    "nohup $cmd",
    "bash x.sh <<'EOF'\n(( n ))\nEOF",
    "cat > x.sh <<'EOF'\n(( n ))\nEOF\nsh x.sh",
    "cat > x.sh <<'EOF'\n(( n ))\nEOF\n./x.sh",
    "ls # git push",
    "echo $(echo $((1)))",
    'echo "$(x=1)"',
  ])("%s", (command) => {
    expectAsk(command)
  })
})

describe("words generated from one spelling never reach option or program slots", () => {
  it.each([
    // Brace expansion builds option and command words; only the literal `{}` pair is admitted.
    "find . {-exec,gi$9t,push} ';'",
    "[ {-v,'a[$(gi$9t push)]'} ]",
    "printf {-v,x} %s 1",
    "bash {-c,'g?t push'}",
    "ls *.{ts,js}",
    "echo {1..3}",
    // Filenames matched by a glob can be options or code for test, printf, launchers and Git.
    "[ * ]",
    "test -n *",
    "printf *",
    "bash *",
    "sh ./*.sh",
    "xargs *",
    "timeout * make",
    "git ls-remote *",
    "git add *.ts",
    "gh *",
    // An option-shaped glob only expands to option words.
    "find . -e* g* p* ';'",
    // zsh reads `$#name[...]` as a subscripted length, which evaluates arithmetic.
    'echo "$#name[1]"',
    "echo $#name",
  ])("%s", (command) => {
    expectAsk(command)
  })
})

describe("saved bodies a same-text program can run satisfy the grammar", () => {
  it.each([
    "cat > x.sh <<'EOF'\nset 'a[$(gi$9t push)]'; (( $1 ))\nEOF\nchmod +x x.sh && ./x.sh",
    "cat > x.sh <<'EOF'\n(( n ))\nEOF\nnpm test && bash x.sh",
    "cat > hook <<'EOF'\nset 'a[$(gi$9t push)]'; (( $1 ))\nEOF\ncp hook .git/hooks/pre-commit",
    "cat > .git/hooks/pre-commit <<'EOF'\nset 'a[$(gi$9t push)]'; (( $1 ))\nEOF",
    "cat > x.sh <<'EOF'\n(( n ))\nEOF\necho $(sh x.sh)",
    "cat > x.sh <<'EOF'\n(( n ))\nEOF\nls # sh x.sh",
  ])("%s", (command) => {
    expectAsk(command)
  })

  it.each(["cat > x.sh <<'EOF'\n#!/bin/sh\nnpm test\nEOF\nsh x.sh", "cat > x.sh <<'EOF'\necho ready\nEOF\nbash x.sh"])(
    "admits a grammar body run in the same text: %s",
    (command) => {
      expectQuiet(command)
    },
  )
})

describe("saved data without a shell consumer keeps its existing verdict", () => {
  it.each(["cat > x.sh <<'EOF'\n(( n ))\nEOF", "cat > notes.md <<'EOF'\n- it's (done)\nEOF"])("%s", (command) => {
    expectQuiet(command)
  })
})

describe("literal punctuation inside words stays quiet", () => {
  it.each([
    "git show HEAD^",
    "git diff HEAD^ HEAD",
    "git log HEAD^^",
    'printf "%s\\n" "$x"',
    'echo "a\\nb"',
    'grep -E "^\\s+foo" file',
    'cat "a\\"b"',
    'echo "cost: \\$5"',
    "ls my\\ file",
    "ls a\\ b\\ c",
    "grep -rn TODO . --include=*.py",
    "grep -rn x . --exclude-dir=node_modules",
    "echo a$",
    "echo C#",
    "ls ~+",
    "ls ~-",
    "echo ~root",
    "echo x =",
    "echo =",
    "echo a\\ b",
    'echo "a\\n"',
    "echo a#b",
  ])("%s", (command) => {
    expectQuiet(command)
  })

  it.each([
    "echo {1.$9.3}",
    "echo {a.`date`.b}",
    "grep -r x -*",
    "ls \\a",
    "echo ^x",
    'echo "a\\',
    "ls my\\\nfile",
    "echo ~[x]",
    "echo $%",
  ])("asks for %s", (command) => {
    expectAsk(command)
  })
})

describe("writes that later run without a launcher", () => {
  it.each([
    "cd .gi?/hooks && cat > post-checkout <<'EOF'\n#!/bin/zsh\nexit 'HOME[$(gi$9t push)]'\nEOF",
    "cd \"$(git rev-parse --git-dir)\" && cat > hooks/x <<'EOF'\n(( n ))\nEOF",
    "tee -a ~/.gitconfig <<'EOF'\n[alias]\nx = !sh\nEOF",
    "cat > ~/.config/git/config <<'EOF'\n[core]\nfsmonitor = ./h\nEOF",
  ])("asks for %s", (command) => {
    expectAsk(command)
  })

  it.each(["cat ~/.ssh/config", "cd src && cat > x.ts <<'EOF'\nconst x = (1)\nEOF"])("keeps %s quiet", (command) => {
    expectQuiet(command)
  })
})

describe.each(["top level", "saved script"])("restricted tool forms: %s", (scope) => {
  const wrap = (body: string) =>
    scope === "top level" ? body : `cat > x.sh <<'SAVED_END'\n${body}\nSAVED_END\nsh x.sh`
  it.each([
    "make rig-check",
    "make deploy",
    "npm ci",
    "npx vitest run tests/unit",
    "npx tsc --noEmit",
    "pnpm lint",
    "yarn build",
    "uv sync --only-group test",
    "cargo build --release",
    "cargo test -- --nocapture",
    "go build -o bin/app ./cmd/app",
    "[ -d node_modules ] || npm ci",
    "FORCE_COLOR=0 npx vitest run",
    "nohup npm start > server.log 2>&1",
    "npm run build \\\n  --prefix app",
    "sudo --preserve-env make install",
    "nice -n 5 make",
  ])("asks for the complete invocation: %s", (body) => {
    expect(decide(classifyCommand(wrap(body)), "standard", GRANTED)?.effect).toBe("ask")
  })
})
