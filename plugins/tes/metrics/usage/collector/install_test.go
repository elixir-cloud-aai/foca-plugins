// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestInstallCopiesAndReplaces(t *testing.T) {
	dir := t.TempDir()
	source := filepath.Join(dir, "source")
	if err := os.WriteFile(source, []byte("binary"), 0o600); err != nil {
		t.Fatal(err)
	}
	dest := filepath.Join(dir, "vol", "bin")
	for range 2 { // a restarted executor installs again
		var stderr bytes.Buffer
		if code := runInstall(&stderr, source, dest, []int{1}); code != 0 {
			t.Fatalf("install: %d %q", code, stderr.String())
		}
		if !strings.HasPrefix(stderr.String(), "\n"+markerPrefix) {
			t.Errorf("setup marker missing: %q", stderr.String())
		}
	}
	data, err := os.ReadFile(filepath.Join(dest, binaryName))
	if err != nil || string(data) != "binary" {
		t.Errorf("copy = %q, %v", data, err)
	}
	entries, _ := os.ReadDir(dest)
	if len(entries) != 1 {
		t.Errorf("temporary files left: %v", entries)
	}
}

func TestInstallFailures(t *testing.T) {
	dir := t.TempDir()
	source := filepath.Join(dir, "source")
	if err := os.WriteFile(source, []byte("binary"), 0o600); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(dir, "file")
	if err := os.WriteFile(file, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	occupied := filepath.Join(dir, "occupied", "bin")
	if err := os.MkdirAll(filepath.Join(occupied, binaryName, "x"), 0o755); err != nil {
		t.Fatal(err)
	}
	cases := map[string][2]string{
		"no source":       {filepath.Join(dir, "missing"), filepath.Join(dir, "a", "bin")},
		"source is a dir": {dir, filepath.Join(dir, "b", "bin")},
		"dest is a file":  {source, filepath.Join(file, "bin")},
		"dest occupied":   {source, occupied},
	}
	for name, paths := range cases {
		var stderr bytes.Buffer
		code := runInstall(&stderr, paths[0], paths[1], []int{1})
		lines := strings.Split(strings.TrimSuffix(stderr.String(), "\n"), "\n")
		if code != 1 || len(lines) != 1 || !strings.HasPrefix(lines[0], "tes-usage: install failed") {
			t.Errorf("%s: exit code %d, stderr %q", name, code, stderr.String())
		}
	}
}
