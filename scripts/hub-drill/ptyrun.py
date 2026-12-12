"""Run a command on a real terminal (a pty) and type answers when it asks: for a drill that has to say 同意 to `sampan connect login`.

  ptyrun.py LOGFILE [--on TEXT ANSWER]... -- COMMAND...

When TEXT shows up in what the command prints (each once, in any order; one that never shows up is simply not answered), ANSWER and a newline are typed. What the command
prints goes to LOGFILE (mode 600), never to this program's own output. The exit code is the command's; 124 if it ran past 150 s.
Standard library only."""
import os
import pty
import select
import sys
import time


def main(argv):
    log = argv[0]
    rest = argv[1:]
    rules = []
    while rest and rest[0] == "--on":
        rules.append((rest[1].encode(), (rest[2] + "\n").encode()))
        rest = rest[3:]
    if not rest or rest[0] != "--":
        print("usage: ptyrun.py LOGFILE [--on TEXT ANSWER]... -- COMMAND...", file=sys.stderr)
        return 2
    cmd = rest[1:]
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(cmd[0], cmd)
    seen, done, deadline = b"", [], time.time() + 150
    with open(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
        while time.time() < deadline:
            if not select.select([fd], [], [], 0.5)[0]:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            out.write(data)
            seen += data
            for rule in [r for r in rules if r not in done and r[0] in seen]:  # in any order: a prompt may not come at all
                os.write(fd, rule[1])
                done.append(rule)
                seen = seen[seen.index(rule[0]) + len(rule[0]):]
        else:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            return 124
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
