// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
)

// The executable of the running process.
const selfExe = "/proc/self/exe"

// Name of the collector in the destination directory.
const binaryName = "tes-usage"

// install copies the executable `source` to `<dest>/tes-usage` (mode 0755,
// via a temporary file and a rename, so that a restarted executor replaces
// it), creates `dest` (0755), and tries to make its parent, the volume,
// sticky and writable for all (01777), so that executors running as other
// users can write their JSON files there; a failed chmod of the volume is
// not an error.
func install(source, dest string) error {
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return err
	}
	// Best effort, as for the volume: an existing directory of another user
	// may still be writable
	_ = os.Chmod(dest, 0o755)
	_ = os.Chmod(filepath.Dir(dest), 0o777|os.ModeSticky)
	in, err := os.Open(source)
	if err != nil {
		return err
	}
	defer in.Close()
	temp, err := os.CreateTemp(dest, "."+binaryName+"-*")
	if err != nil {
		return err
	}
	defer os.Remove(temp.Name())
	if _, err := io.Copy(temp, in); err != nil {
		_ = temp.Close()
		return err
	}
	if err := temp.Chmod(0o755); err != nil {
		_ = temp.Close()
		return err
	}
	if err := temp.Close(); err != nil {
		return err
	}
	return os.Rename(temp.Name(), filepath.Join(dest, binaryName))
}

// runInstall installs the collector and prints the setup marker as its last
// write; 1 with a one-line message on an error, so that the task fails
// before its own executors run.
func runInstall(stderr io.Writer, source, dest string, wrapped []int) int {
	if err := install(source, dest); err != nil {
		fmt.Fprintf(stderr, "tes-usage: install failed: %v\n", err)
		return 1
	}
	_, _ = stderr.Write(markerBlock(Record{
		V: 1, Kind: kindSetup, Wrapped: wrapped, Collector: version,
	}))
	return 0
}
