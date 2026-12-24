// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// Environment variable that makes the test binary run as the collector
// (`main`), for the end-to-end tests.
const asCollector = "TES_USAGE_TEST_MAIN"

func TestMain(m *testing.M) {
	if os.Getenv(asCollector) == "1" {
		main()
	}
	os.Exit(m.Run())
}

// collector runs the test binary as the collector with the given arguments
// and standard input, and returns its standard output, standard error and
// exit code.
func collector(t *testing.T, stdin string, args ...string) (string, string, int) {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	return collectorAt(t, self, stdin, args...)
}

// collectorAt runs a copy of the test binary as the collector, as
// `collector` does.
func collectorAt(t *testing.T, path, stdin string, args ...string) (string, string, int) {
	t.Helper()
	cmd := exec.Command(path, args...)
	cmd.Env = append(os.Environ(), asCollector+"=1")
	cmd.Stdin = strings.NewReader(stdin)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	var exitErr *exec.ExitError
	if err != nil && !errors.As(err, &exitErr) {
		t.Fatal(err)
	}
	return stdout.String(), stderr.String(), cmd.ProcessState.ExitCode()
}

func TestEndToEndKeepsStreams(t *testing.T) {
	volume := t.TempDir()
	out := filepath.Join(volume, "1.json")
	script := `cat; printf 'to stderr' >&2; printf 'to stdout\n'; exit 9`
	stdout, stderr, code := collector(t, "from stdin\n",
		"run", "--executor", "1", "--out", out, "--", "sh", "-c", script)
	if code != 9 {
		t.Errorf("exit code %d, want 9", code)
	}
	if stdout != "from stdin\nto stdout\n" {
		t.Errorf("stdout = %q, changed", stdout)
	}
	user, markerLine, found := strings.Cut(stderr, "\n"+markerPrefix)
	if !found || user != "to stderr" {
		t.Fatalf("stderr = %q", stderr)
	}
	if strings.Count(markerLine, "\n") != 1 || !strings.HasSuffix(markerLine, "\n") {
		t.Errorf("marker isn't the last line: %q", markerLine)
	}
	record := lastMarker(t, stderr)
	if *record.ExitCode != 9 || *record.Executor != 1 {
		t.Errorf("marker %s", marker(record))
	}
	if strings.Contains(stderr, "sh") || strings.Contains(stderr, out) {
		t.Errorf("marker names the command or files: %q", stderr)
	}
}

func TestEndToEndSignalDeath(t *testing.T) {
	out := filepath.Join(t.TempDir(), "1.json")
	_, stderr, code := collector(t, "", "run", "--executor", "3", "--out", out, "--",
		"sh", "-c", "kill -KILL $$")
	if code != 137 || *lastMarker(t, stderr).ExitCode != 137 {
		t.Errorf("exit code %d, stderr %q", code, stderr)
	}
}

func TestEndToEndInstallRunSummary(t *testing.T) {
	volume := t.TempDir()
	bin := filepath.Join(volume, "bin")
	_, stderr, code := collector(t, "", "install", "--dest", bin, "--wrapped", "1,2")
	if code != 0 {
		t.Fatalf("install: %d %q", code, stderr)
	}
	setup := lastMarker(t, stderr)
	if setup.Kind != kindSetup || !reflect.DeepEqual(setup.Wrapped, []int{1, 2}) ||
		setup.Collector != version {
		t.Errorf("setup marker %s", marker(setup))
	}
	installed := filepath.Join(bin, binaryName)
	info, err := os.Stat(installed)
	if err != nil || info.Mode().Perm() != 0o755 {
		t.Fatalf("installed collector: %v %v", info, err)
	}
	if info, err := os.Stat(volume); err != nil || info.Mode()&os.ModeSticky == 0 ||
		info.Mode().Perm() != 0o777 {
		t.Errorf("volume mode %v, %v", info.Mode(), err)
	}
	// The installed copy (of the test binary) runs and summarizes
	if _, stderr, code := collectorAt(t, installed, "", "run", "--executor", "1", "--out",
		filepath.Join(volume, "1.json"), "--", "true"); code != 0 {
		t.Fatalf("run: %d %q", code, stderr)
	}
	_, stderr, code = collectorAt(t, installed, "", "summary", "--dir", volume, "--wrapped", "1,2")
	if code != 0 {
		t.Fatalf("summary: %d", code)
	}
	lines := strings.Split(strings.Trim(stderr, "\n"), "\n")
	if len(lines) != 1 {
		t.Fatalf("summary lines %q, want one (executor 2 has no file)", stderr)
	}
	summary := lastMarker(t, stderr)
	if summary.Kind != kindSummary || *summary.Executor != 1 {
		t.Errorf("summary marker %s", marker(summary))
	}
}

func TestDispatchRefusesWrongArguments(t *testing.T) {
	out := "/v/1.json"
	cases := [][]string{
		{},
		{"unknown"},
		{"run"},
		{"run", "--executor", "1", "--out", out},
		{"run", "--executor", "1", "--out", out, "--"},
		{"run", "--executor", "1", "--out", out, "true"},
		{"run", "--out", out, "--", "true"},
		{"run", "--executor", "-1", "--out", out, "--", "true"},
		{"run", "--executor", "1", "--", "true"},
		{"run", "--executor", "x", "--out", out, "--", "true"},
		{"install", "--dest", "/v/bin"},
		{"install", "--wrapped", "1"},
		{"install", "--dest", "/v/bin", "--wrapped", "1", "extra"},
		{"install", "--dest", "/v/bin", "--wrapped", "2,1"},
		{"install", "--dest", "/v/bin", "--wrapped", "1,1"},
		{"install", "--dest", "/v/bin", "--wrapped", "01"},
		{"install", "--dest", "/v/bin", "--wrapped", "-1"},
		{"install", "--dest", "/v/bin", "--wrapped", "1,"},
		{"install", "--other"},
		{"summary", "--dir", "/v"},
		{"summary", "--dir", "/v", "--wrapped", "a"},
	}
	for _, args := range cases {
		sys, stderr := testSystem(t, nil)
		if code := dispatch(sys, args); code != exitUsage || !strings.Contains(stderr.String(), "usage") {
			t.Errorf("%q: exit code %d, stderr %q", args, code, stderr.String())
		}
	}
}

func TestDispatchVersion(t *testing.T) {
	sys, stderr := testSystem(t, nil)
	if code := dispatch(sys, []string{"version"}); code != 0 || stderr.String() != version+"\n" {
		t.Errorf("version: %d %q", code, stderr.String())
	}
}

func TestParseRunKeepsCommandArguments(t *testing.T) {
	opts, argv, err := parseRun([]string{
		"--executor", "2", "--out", "/v/2.json", "--no-marker", "--", "prog", "--executor", "--",
	})
	if err != nil || opts != (runOptions{executor: 2, out: "/v/2.json", noMarker: true}) ||
		!reflect.DeepEqual(argv, []string{"prog", "--executor", "--"}) {
		t.Errorf("parseRun = %+v, %q, %v", opts, argv, err)
	}
}
