// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// testSystem builds a system with fake cgroup roots (none: method
// `rusage`) whose standard error is a buffer.
func testSystem(t *testing.T, files map[string]string) (system, *bytes.Buffer) {
	t.Helper()
	stderr := &bytes.Buffer{}
	sys := hostSystem()
	sys.stderr = stderr
	sys.pid = 42
	sys.roots = fakeRoots(t, files)
	return sys, stderr
}

// lastMarker parses the marker at the end of an output.
func lastMarker(t *testing.T, output string) Record {
	t.Helper()
	if !strings.HasSuffix(output, "\n") {
		t.Fatalf("output doesn't end with a newline: %q", output)
	}
	lines := strings.Split(strings.TrimSuffix(output, "\n"), "\n")
	last := lines[len(lines)-1]
	if !strings.HasPrefix(last, markerPrefix) {
		t.Fatalf("no marker at the end of %q", output)
	}
	var record Record
	if err := json.Unmarshal([]byte(strings.TrimPrefix(last, markerPrefix)), &record); err != nil {
		t.Fatal(err)
	}
	return record
}

func TestRunPassesExitCodes(t *testing.T) {
	cases := map[string]int{
		"exit 0":        0,
		"exit 3":        3,
		"exit 255":      255,
		"kill -9 $$":    137,
		"kill -TERM $$": 143,
	}
	for script, want := range cases {
		sys, stderr := testSystem(t, nil)
		out := filepath.Join(t.TempDir(), "1.json")
		code := run(sys, runOptions{executor: 1, out: out}, []string{"sh", "-c", script})
		if code != want {
			t.Errorf("%q: exit code %d, want %d", script, code, want)
		}
		record := lastMarker(t, stderr.String())
		if *record.ExitCode != want || *record.Executor != 1 || record.Kind != kindExecutor {
			t.Errorf("%q: marker %+v", script, record)
		}
		data, err := os.ReadFile(out)
		if err != nil || "TES-USAGE/1 "+string(data) != strings.TrimSpace(stderr.String()) {
			t.Errorf("%q: JSON file %q differs from marker %q", script, data, stderr.String())
		}
	}
}

func TestRunWithoutCgroupUsesRusage(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	out := filepath.Join(t.TempDir(), "2.json")
	// Burns some CPU time in a child of the child
	script := `i=0; while [ $i -lt 20000 ]; do i=$((i+1)); done`
	if code := run(sys, runOptions{executor: 2, out: out}, []string{"sh", "-c", script}); code != 0 {
		t.Fatalf("exit code %d", code)
	}
	record := lastMarker(t, stderr.String())
	if record.Method != methodRusage || record.CPUSeconds == nil ||
		*record.CPUSeconds != *record.CPUUserSeconds+*record.CPUSystemSeconds ||
		record.MaxRSSBytes == nil || *record.MaxRSSBytes == 0 ||
		record.WallSeconds == nil || *record.WallSeconds == 0 {
		t.Errorf("rusage record %s", marker(record))
	}
	if record.MemoryPeakBytes != nil || record.OOMKills != nil || record.IOReadBytes != nil {
		t.Errorf("cgroup fields with method rusage: %s", marker(record))
	}
}

func TestRunWithCgroup(t *testing.T) {
	sys, stderr := testSystem(t, containerFiles)
	out := filepath.Join(t.TempDir(), "1.json")
	if code := run(sys, runOptions{executor: 1, out: out}, []string{"true"}); code != 0 {
		t.Fatalf("exit code %d", code)
	}
	record := lastMarker(t, stderr.String())
	if record.Method != methodCgroup2 || *record.CPUSeconds != 10_120_000 ||
		*record.MemoryPeakBytes != 734003200 || *record.OOMKills != 1 ||
		*record.IOReadBytes != 1048577 || *record.MemoryLimitBytes != 2147483648 ||
		*record.CPULimitCores != 1_500_000 || record.MaxRSSBytes == nil {
		t.Errorf("cgroup record %s", marker(record))
	}
}

func TestRunNoMarker(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	out := filepath.Join(t.TempDir(), "1.json")
	code := run(sys, runOptions{executor: 1, out: out, noMarker: true}, []string{"sh", "-c", "exit 4"})
	if code != 4 || stderr.Len() != 0 {
		t.Errorf("exit code %d, stderr %q", code, stderr.String())
	}
	data, err := os.ReadFile(out)
	if err != nil {
		t.Fatal(err)
	}
	record, err := decodeExecutor(data, 1)
	if err != nil || *record.ExitCode != 4 {
		t.Errorf("JSON file %q: %v", data, err)
	}
}

func TestRunCantStart(t *testing.T) {
	dir := t.TempDir()
	plain := filepath.Join(dir, "plain")
	if err := os.WriteFile(plain, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	broken := filepath.Join(dir, "broken")
	if err := os.WriteFile(broken, []byte("\x7fELF garbage"), 0o755); err != nil {
		t.Fatal(err)
	}
	cases := map[string]int{
		"no-such-program-tes-usage":   exitNotFound,
		filepath.Join(dir, "missing"): exitNotFound,
		plain:                         exitNotExecutable,
		dir:                           exitNotExecutable,
		broken:                        exitNotExecutable,
	}
	for program, want := range cases {
		sys, stderr := testSystem(t, nil)
		out := filepath.Join(t.TempDir(), "1.json")
		if code := run(sys, runOptions{executor: 1, out: out}, []string{program, "secret-arg"}); code != want {
			t.Errorf("%s: exit code %d, want %d", program, code, want)
		}
		output := stderr.String()
		record := lastMarker(t, output)
		if *record.ExitCode != want || record.WallSeconds != nil {
			t.Errorf("%s: marker %s", program, marker(record))
		}
		if strings.Contains(output, program) || strings.Contains(output, "secret-arg") {
			t.Errorf("%s: output names the command: %q", program, output)
		}
	}
}

const notWritten = "tes-usage: usage record not written\n"

func TestRunReplacesLinks(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	dir := t.TempDir()
	target := filepath.Join(dir, "target")
	link := filepath.Join(dir, "1.json")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	if code := run(sys, runOptions{executor: 1, out: link}, []string{"true"}); code != 0 {
		t.Fatalf("exit code %d", code)
	}
	if _, err := os.Stat(target); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("link followed: %v", err)
	}
	if info, err := os.Lstat(link); err != nil || !info.Mode().IsRegular() {
		t.Errorf("record not a regular file: %v %v", info, err)
	}
	if strings.Contains(stderr.String(), notWritten) {
		t.Errorf("record reported as not written: %q", stderr.String())
	}
	lastMarker(t, stderr.String())
}

func TestRunRemovesStaleRecord(t *testing.T) {
	sys, _ := testSystem(t, nil)
	out := filepath.Join(t.TempDir(), "1.json")
	if err := os.WriteFile(out, []byte(`{"stale":true}`), 0o644); err != nil {
		t.Fatal(err)
	}
	// The command sees no record of an earlier attempt
	code := run(sys, runOptions{executor: 1, out: out}, []string{"sh", "-c", `test ! -e "$0"`, out})
	if code != 0 {
		t.Errorf("record of an earlier attempt still there (exit code %d)", code)
	}
}

func TestRunSaysWhenRecordIsNotWritten(t *testing.T) {
	cases := map[string]func(out string) []string{
		// The directory is missing
		"missing directory": func(string) []string { return []string{"true"} },
		// The command leaves a FIFO without a reader: opening it must not block
		"fifo": func(out string) []string { return []string{"sh", "-c", `mkfifo "$0"`, out} },
		// The command leaves a directory
		"directory": func(out string) []string { return []string{"sh", "-c", `mkdir "$0"`, out} },
	}
	for name, argv := range cases {
		for _, noMarker := range []bool{false, true} {
			out := filepath.Join(t.TempDir(), "1.json")
			if name == "missing directory" {
				out = filepath.Join(t.TempDir(), "no", "1.json")
			}
			sys, stderr := testSystem(t, nil)
			done := make(chan int, 1)
			go func() {
				done <- run(sys, runOptions{executor: 1, out: out, noMarker: noMarker}, argv(out))
			}()
			select {
			case code := <-done:
				if code != 0 {
					t.Fatalf("%s: exit code %d", name, code)
				}
			case <-time.After(3 * time.Second):
				t.Fatalf("%s: collector blocked", name)
			}
			if noMarker {
				if stderr.String() != notWritten {
					t.Errorf("%s: stderr %q", name, stderr.String())
				}
				continue
			}
			if !strings.HasPrefix(stderr.String(), notWritten) {
				t.Errorf("%s: no message in %q", name, stderr.String())
			}
			lastMarker(t, stderr.String())
		}
	}
}

func TestRunForwardsSignals(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	dir := t.TempDir()
	ready := filepath.Join(dir, "ready")
	script := `trap 'exit 42' TERM; : > "$1"; while :; do sleep 0.05; done`
	done := make(chan int)
	go func() {
		done <- run(sys, runOptions{executor: 1, out: filepath.Join(dir, "1.json")},
			[]string{"sh", "-c", script, "sh", ready})
	}()
	deadline := time.Now().Add(10 * time.Second)
	for {
		if _, err := os.Stat(ready); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("child didn't start")
		}
		time.Sleep(10 * time.Millisecond)
	}
	// The collector catches the signal (it would stop the test otherwise)
	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case code := <-done:
		if code != 42 {
			t.Errorf("exit code %d, want 42 (trap of the forwarded signal)", code)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("signal not forwarded")
	}
	lastMarker(t, stderr.String())
}

func TestRunAsPID1SkipsSubreaper(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	sys.pid = 1 // no prctl call
	called := false
	sys.subreap = func() error { called = true; return nil }
	code := run(sys, runOptions{executor: 1, out: filepath.Join(t.TempDir(), "1.json")},
		[]string{"sh", "-c", "exit 5"})
	if code != 5 || called {
		t.Errorf("exit code %d, subreaper %v", code, called)
	}
	lastMarker(t, stderr.String())
}

// The command orphans a short-lived child (the inner shell exits at once),
// which the test process inherits as a subreaper (as the collector does),
// and exits with 5 once that child is gone. `kill -0` succeeds on a zombie,
// so the child is gone only once `reap` has reaped it while waiting for the
// command; without that, the command gives up and exits with 9.
const orphanScript = `sh -c 'sleep 0.05 & echo $! > "$0"' "$0"
p=$(cat "$0"); i=0
while kill -0 "$p" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -gt 500 ] && exit 9; sleep 0.01
done
exit 5`

func TestReapReapsOrphans(t *testing.T) {
	// The test process stays a subreaper (as after TestRunBecomesSubreaper)
	if err := becomeSubreaper(); err != nil {
		t.Fatalf("prctl: %v", err)
	}
	pidFile := filepath.Join(t.TempDir(), "orphan.pid")
	process, err := os.StartProcess("/bin/sh", []string{"sh", "-c", orphanScript, pidFile},
		&os.ProcAttr{Files: []*os.File{nil, os.Stdout, os.Stderr}})
	if err != nil {
		t.Fatal(err)
	}
	status, err := reap(process.Pid)
	if err != nil || status.ExitStatus() != 5 {
		t.Fatalf("orphan not reaped while waiting: status %d, %v", status.ExitStatus(), err)
	}
}

func TestRunBecomesSubreaper(t *testing.T) {
	if err := becomeSubreaper(); err != nil {
		t.Fatalf("prctl: %v", err)
	}
	sys, _ := testSystem(t, nil)
	called := false
	sys.subreap = func() error { called = true; return nil }
	run(sys, runOptions{executor: 1, out: filepath.Join(t.TempDir(), "1.json")}, []string{"true"})
	if !called {
		t.Error("subreaper not set when not PID 1")
	}
}

func TestRunWaitError(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	sys.waitChild = func(pid int) (syscall.WaitStatus, error) {
		_, _ = reap(pid)
		return 0, syscall.ECHILD
	}
	out := filepath.Join(t.TempDir(), "1.json")
	code := run(sys, runOptions{executor: 1, out: out}, []string{"true"})
	if code != exitCollector {
		t.Errorf("exit code %d after a failed wait, want %d", code, exitCollector)
	}
	// No record and no marker: the command's exit status is unknown
	if stderr.String() != "tes-usage: lost track of the command\n" {
		t.Errorf("stderr %q", stderr.String())
	}
	if _, err := os.Stat(out); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("record written: %v", err)
	}
}

func TestRunRusageError(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	sys.rusage = func() (syscall.Rusage, error) { return syscall.Rusage{}, syscall.EINVAL }
	code := run(sys, runOptions{executor: 1, out: filepath.Join(t.TempDir(), "1.json")}, []string{"true"})
	if code != 0 {
		t.Errorf("exit code %d", code)
	}
	record := lastMarker(t, stderr.String())
	if record.Method != methodRusage || record.CPUSeconds != nil || record.MaxRSSBytes != nil {
		t.Errorf("record without rusage: %s", marker(record))
	}
}

func TestReapErrors(t *testing.T) {
	// No children: wait4 fails with ECHILD
	if _, err := reap(1 << 22); !errors.Is(err, syscall.ECHILD) {
		t.Errorf("reap without children: %v", err)
	}
}

func TestStartProcessFailure(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	// Found by LookPath, but an empty file with the executable bit gives
	// ENOEXEC from execve
	empty := filepath.Join(t.TempDir(), "empty")
	if err := os.WriteFile(empty, nil, 0o755); err != nil {
		t.Fatal(err)
	}
	code := run(sys, runOptions{executor: 1, out: filepath.Join(t.TempDir(), "1.json")}, []string{empty})
	if code != exitNotExecutable {
		t.Errorf("exit code %d", code)
	}
	lastMarker(t, stderr.String())
}
