/** The inspection allow is a positive, stateless model: reads and configured verification only. */
import { symlinkSync } from "node:fs"
import { basename, resolve } from "node:path"
import { describe, expect, it } from "vitest"
import { classifyCommand } from "../../../src/guardrails.ts"
import { inspectionSafe, inspectionSequence } from "../../../src/inspection.ts"
import { Project } from "../../helpers/harness.ts"

describe("inspection allow", () => {
  it.each(["jq -n 'e''nv'", "jq -n e'nv'", "jq -n 'e'nv", "jq -n --arg name 'e''nv' ."])(
    "refuses a jq ambient builtin after shell word decoding: %s",
    (command) => {
      expect(inspectionSafe(command)).toMatchObject({ ok: false, reason: "jq ambient or input builtin" })
    },
  )

  it.each([
    "git diff HEAD --stat",
    "git log --oneline -5",
    "git status --short",
    "git show HEAD:src/a.ts",
    "sed -n 1,20p src/a.ts",
    "grep -n pattern -A 40 src/a.ts",
    "find . -name '*.py'",
    "sort -u file.txt",
    "rg -n TODO src",
    "ls 2>/dev/null",
    "echo ====",
    "gh pr view 1 --json headRefOid",
    "cat src/a.ts",
    "python -m pytest tests -q",
    ".venv/bin/python -m pytest tests -q",
    "PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest tests -q",
    "uv run pytest tests -q",
    "uv run ruff check src",
    "npm test",
    "npm run check",
    "make test",
    "git config --get core.branch",
    "sed -n /a/p file.txt",
    "grep -e /a/p file.txt",
    'grep "foo bar" file.txt',
    "npm test -- --run",
    "npm run test -- --run",
    "uv run python -m pytest -q",
    "ls 2>&1",
    "git status >&2",
    "cat src/a.ts 1>&2",
    "cat src/a.ts 2>&1",
    'echo "exit=$?"',
    "echo $? $# $$ $!",
    'echo "${?} ${#} ${$} ${!}"',
    "pytest tests -q -p no:cacheprovider",
    "python -m pytest -p no:cacheprovider tests",
    ".venv/bin/python -m pytest tests -q -p no:cacheprovider",
    "uv run pytest -p no:cacheprovider tests",
    "CI=1 npm test -- --run",
    "PYTHONDONTWRITEBYTECODE=1 uv run python -m pytest -q",
    "NO_COLOR=1 rg x",
    "git remote",
    "git config --get user.name",
  ])("allows %s", (command) => {
    expect(inspectionSafe(command), command).toMatchObject({ ok: true })
  })

  it.each([
    "cat src/a.ts > out.txt",
    "sort -o out.txt src/a.ts",
    "sort --output=out.txt src/a.ts",
    "find . -fls out.txt",
    "find . -fprintf out.txt %p",
    "find . -exec cat {} ;",
    "git add src/a.ts",
    "git diff --output=out.txt",
    "bash script.sh",
    "python script.py",
    "python -c 'print(1)'",
    "node script.js",
    "awk '{print $1}' file",
    "npx vitest run",
    "npm run format",
    "npm run build",
    "make format",
    "rg --pre cat pattern",
    "sed -i s/a/b/ file",
    "echo hi > out.txt",
    "uv run python script.py",
    "/bin/cat src/a.ts",
    "./cat src/a.ts",
    "../bin/cat src/a.ts",
    "./pytest tests -q",
    "ls && ./evil",
    "cat src/a.ts; ./evil",
    "cat /etc/passwd",
    "cat ''/etc/passwd",
    'cat ""/etc/passwd',
    "cat ~/.ssh/id_rsa",
    "grep -f../secret x",
    "grep root <~/.ssh/id_rsa",
    "cat x <~/.ssh/id_rsa",
    "cat x<~/secret",
    "cat x</etc/passwd",
    "jq -f prog.jq data.json",
    "git config --get core.sshCommand",
    "jq -n env",
    "git config --list",
    "git config --get http.extraheader",
    "cat C:\\Users\\me\\.ssh\\id_rsa",
    'cat "$HOME/x"',
    "cat src/a.ts > out.txt 2>&1",
    "cat src/a.ts 2>errors.log",
    'echo "$HOME"',
    'echo "$(rm -rf /)"',
    "echo `id`",
    'echo "$?$(id)"',
    "echo ${#HOME}",
    "echo ${!HOME}",
    "pytest -p evil tests",
    "pytest -p no:cacheprovider -p evil tests",
    "pytest -pno:cacheprovider tests",
    "pytest -c other.ini tests",
  ])("does not allow %s", (command) => {
    expect(inspectionSafe(command).ok, command).toBe(false)
  })

  it.each([
    "FOO=1 npm test -- a",
    "FOO=1 uv run python -m pytest",
    "PYTHONPATH=/tmp/opencode/review-gate uv run python -m pytest",
    "NODE_OPTIONS=--require=./hook.js npm test -- --run",
    "PYTHONPATH=vendor python -m pytest -q",
    "FOO=1 rg x",
    "FOO=1 grep x f",
    "FOO=1 jq . f",
    "RIPGREP_CONFIG_PATH=cfg rg x",
    "CI=$HOME rg x",
  ])("admits only allowlisted literal prefix assignments: %s", (command) => {
    expect(inspectionSafe(command).ok, command).toBe(false)
  })

  it.each([
    "git config --get remote.origin.url",
    "git config --get remote.origin.pushurl",
    "git config --get remote.up.stream.url",
    "git config --get 'remote.origin.url'",
    "git config --get remote\\.origin.url",
    "git config --get-all REMOTE.origin.URL",
    "git config --get sendemail.smtppass",
    "git remote -v",
    "git remote --verbose",
    "git remote get-url origin",
    "git remote show origin",
    "git var -l",
    "git config --get branch.main.remote",
    "env git remote get-url origin",
    "time git remote -v",
    "nice git remote -v",
    "env git var -l",
  ])("never prints a configured remote URL or credential: %s", (command) => {
    expect(inspectionSafe(command).ok, command).toBe(false)
  })

  it("keeps the rtk listing out of the quiet set while the shell guard classifies it as an ordinary command", () => {
    // `ls src` is quiet in a role agent; the rtk spellings are not, so the evidence guidance sends role agents to raw `ls`.
    expect(inspectionSafe("ls src")).toMatchObject({ ok: true })
    for (const command of ["rtk ls src", "rtk recall 0123456789abcdef"]) {
      expect(inspectionSafe(command).ok, command).toBe(false)
      expect(classifyCommand(command).kind, command).toBe("other")
    }
  })

  it("is stateless and independent of the environment", () => {
    const before = inspectionSafe("git diff --stat")
    process.env.PYTEST_ADDOPTS = "-p evil"
    try {
      expect(inspectionSafe("git diff --stat")).toEqual(before)
    } finally {
      delete process.env.PYTEST_ADDOPTS
    }
  })
})

describe("inspection sequence", () => {
  it.each([
    "git status --porcelain && git diff --stat",
    "sed -n 1,20p src/a.ts | head -n 5",
    "echo ok && git status --porcelain",
    "git show-ref --verify --quiet refs/heads/main && echo present || echo absent",
  ])("allows a compound of proven commands: %s", (command) => {
    expect(inspectionSequence(command, "/repo", "standard", () => true)).toMatchObject({
      ok: true,
      kind: "inspection",
      directory: "/repo",
    })
  })

  it("moves the effective directory on a literal cd and marks verification", () => {
    expect(inspectionSequence("cd /tmp/opencode/review-x && pytest -q", "/repo", "standard", () => true)).toMatchObject(
      {
        ok: true,
        kind: "verification",
        directory: resolve("/tmp/opencode/review-x"),
      },
    )
  })

  it.each([
    "echo ok && cd %s && pytest -q",
    "cd %s | pytest -q",
    "echo ok | cd %s && pytest -q",
    "echo ok || cd %s && pytest -q",
    "cd %s || pytest -q",
    "cd %s; pytest -q",
    "cd %s\npytest -q",
    "cd %s && echo ok || pytest -q",
    "cd %s && echo ok; pytest -q",
    "cd %s && echo ok\npytest -q",
    "cd %s && echo ok & pytest -q",
    "cd %s && && pytest -q",
    "cd %s && echo ok && 'cd' / && pytest -q",
  ])("refuses a command with an unproven effective directory: %s", (shape) => {
    const directory = resolve("review tree").replaceAll("\\", "/")
    const command = shape.replace("%s", `"${directory}"`)
    expect(inspectionSequence(command, process.cwd(), "standard", () => true).ok).toBe(false)
  })

  it.each(["ls && ./evil", "cd relative && pytest -q", "cd /tmp/x &&", "git status && ./pytest"])(
    "refuses %s",
    (command) => {
      expect(inspectionSequence(command, "/repo", "standard", () => true).ok).toBe(false)
    },
  )
})

describe("inspection containment", () => {
  const sequence = (command: string, directory: string) =>
    inspectionSequence(command, directory, "standard", () => true)

  it("admits operands that resolve inside the effective directory", () => {
    const project = new Project()
    project.write("tests/.keep", "")
    project.write("pyproject.toml", "[project]\n")
    expect(sequence("cat tests/../pyproject.toml", project.root)).toMatchObject({ ok: true, kind: "inspection" })
    // A non-existent operand keeps the lexical containment proof.
    expect(sequence("cat tests/../missing.toml", project.root).ok).toBe(true)
    expect(sequence("cat /dev/null", project.root).ok).toBe(true)
    // A POSIX absolute operand resolves inside the tree; a Windows drive operand stays outside the positive model.
    expect(sequence(`cat ${project.path("pyproject.toml")}`, project.root).ok).toBe(process.platform !== "win32")
  })

  it("judges containment in the directory a literal cd establishes", () => {
    const project = new Project()
    project.write("sub/deep/.keep", "")
    project.write("sub/file.txt", "x")
    project.write("root.txt", "x")
    // Single quotes keep a Windows path's backslashes literal; an unquoted one is a shell escape and is refused.
    const cd = `cd '${project.path("sub")}'`
    expect(sequence(`${cd} && cat deep/../file.txt`, project.root)).toMatchObject({
      ok: true,
      directory: project.path("sub"),
    })
    // Leaving the effective directory is an escape even when the target stays inside the project root.
    expect(sequence(`${cd} && cat ../root.txt`, project.root).ok).toBe(false)
    expect(sequence(`${cd} && cat ../../etc/passwd`, project.root).ok).toBe(false)
  })

  it("refuses operands that escape the effective directory", () => {
    const project = new Project()
    project.write("file.txt", "x")
    const outside = new Project()
    outside.write("secret.txt", "secret")
    expect(sequence("cat ../outside.txt", project.root).ok).toBe(false)
    expect(sequence("cat ..", project.root).ok).toBe(false)
    expect(sequence("cat /etc/passwd", project.root).ok).toBe(false)
    expect(sequence("cat /dev/urandom", project.root).ok).toBe(false)
    expect(sequence("cat ~/.ssh/id_rsa", project.root).ok).toBe(false)
    expect(sequence("cat C:\\Users\\me\\.ssh\\id_rsa", project.root).ok).toBe(false)
    expect(sequence("cat \\\\server\\share\\secret.txt", project.root).ok).toBe(false)
    expect(sequence(`cat ../${basename(outside.root)}/secret.txt`, project.root).ok).toBe(false)
    // A symlink or junction that resolves outside the tree is an escape even when its spelling is relative.
    symlinkSync(outside.root, project.path("linked"), "junction")
    expect(sequence("cat linked/secret.txt", project.root).ok).toBe(false)
  })
})
