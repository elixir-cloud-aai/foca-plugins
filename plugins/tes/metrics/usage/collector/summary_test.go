// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

func TestSummaryRepeatsValidFiles(t *testing.T) {
	dir := t.TempDir()
	write := func(name string, data []byte) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name), data, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	one := full()
	write("1.json", encode(one))
	three := full()
	executor := 3
	three.Executor = &executor
	write("3.json", encode(three))
	write("4.json", encode(one))                                                     // another executor's record
	write("5.json", append(encode(full()), bytes.Repeat([]byte(" "), maxRecord)...)) // too large
	if err := os.Mkdir(filepath.Join(dir, "6.json"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(dir, "1.json"), filepath.Join(dir, "7.json")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "8.json"), 0o644); err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	if code := runSummary(&stderr, dir, []int{1, 2, 3, 4, 5, 6, 7, 8}); code != 0 {
		t.Fatalf("exit code %d", code)
	}
	one.Kind, three.Kind = kindSummary, kindSummary
	want := "\n" + string(marker(one)) + "\n" + string(marker(three)) + "\n"
	if stderr.String() != want {
		t.Errorf("summary =\n%q\nwant\n%q", stderr.String(), want)
	}
}

func TestSummaryWithoutFiles(t *testing.T) {
	var stderr bytes.Buffer
	if code := runSummary(&stderr, t.TempDir(), []int{1}); code != 0 || stderr.Len() != 0 {
		t.Errorf("exit code %d, output %q", code, stderr.String())
	}
}
