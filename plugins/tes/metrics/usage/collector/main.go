// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

// Command tes-usage measures the executors of TES tasks from inside their
// containers, for the FOCA plugin `tes.metrics.usage` (contract `usage.v1`).
//
//	tes-usage install --dest <volume>/bin --wrapped <i,j,...>
//	tes-usage run --executor <i> --out <volume>/<i>.json [--no-marker] -- <argv>...
//	tes-usage summary --dir <volume> --wrapped <i,j,...>
//
// `install` copies the collector into the task's volume (the plugin's setup
// executor), `run` runs an executor's command under it and reports CPU
// time, peak memory and more as a marker line on standard error and a JSON
// file, `summary` repeats the executors' JSON files as marker lines (the
// plugin's summary executor). Wrong arguments exit with 125.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

// Exit code of wrong arguments (not one of a command's usual ones).
const exitUsage = exitCollector

// errUsage marks wrong arguments.
var errUsage = errors.New("wrong arguments")

// parseIndexes reads a comma-separated list of executor indexes, strictly
// increasing, at least one.
func parseIndexes(text string) ([]int, error) {
	var indexes []int
	for _, part := range strings.Split(text, ",") {
		index, err := strconv.Atoi(part)
		if err != nil || index < 0 || part != strconv.Itoa(index) ||
			(len(indexes) > 0 && index <= indexes[len(indexes)-1]) {
			return nil, errUsage
		}
		indexes = append(indexes, index)
	}
	return indexes, nil
}

// flags creates the flag set of a subcommand; it reports nothing itself.
func flags(name string) *flag.FlagSet {
	set := flag.NewFlagSet(name, flag.ContinueOnError)
	set.SetOutput(io.Discard)
	return set
}

// parseRun reads the arguments of `run`: the options, then `--` and the
// command (at least its program).
func parseRun(args []string) (runOptions, []string, error) {
	set := flags("run")
	executor := set.Int("executor", -1, "")
	out := set.String("out", "", "")
	noMarker := set.Bool("no-marker", false, "")
	if err := set.Parse(args); err != nil {
		return runOptions{}, nil, errUsage
	}
	argv := set.Args()
	separator := len(args) - len(argv) - 1
	if *executor < 0 || *out == "" || len(argv) == 0 || separator < 0 ||
		args[separator] != "--" {
		return runOptions{}, nil, errUsage
	}
	return runOptions{executor: *executor, out: *out, noMarker: *noMarker}, argv, nil
}

// parseList reads the arguments of `install` and `summary`: a directory
// option and `--wrapped`, nothing else.
func parseList(name, dirFlag string, args []string) (string, []int, error) {
	set := flags(name)
	dir := set.String(dirFlag, "", "")
	wrapped := set.String("wrapped", "", "")
	if err := set.Parse(args); err != nil || set.NArg() != 0 || *dir == "" {
		return "", nil, errUsage
	}
	indexes, err := parseIndexes(*wrapped)
	if err != nil {
		return "", nil, err
	}
	return *dir, indexes, nil
}

// usage reports wrong arguments.
func usage(stderr io.Writer) int {
	fmt.Fprintln(stderr, "tes-usage: wrong arguments; usage:"+
		" install --dest DIR --wrapped I,J,..."+
		" | run --executor I --out FILE [--no-marker] -- PROGRAM [ARG...]"+
		" | summary --dir DIR --wrapped I,J,...")
	return exitUsage
}

// dispatch runs a subcommand and returns the exit code.
func dispatch(sys system, args []string) int {
	if len(args) == 0 {
		return usage(sys.stderr)
	}
	switch args[0] {
	case "install":
		dest, wrapped, err := parseList("install", "dest", args[1:])
		if err != nil {
			return usage(sys.stderr)
		}
		return runInstall(sys.stderr, selfExe, dest, wrapped)
	case "run":
		opts, argv, err := parseRun(args[1:])
		if err != nil {
			return usage(sys.stderr)
		}
		return run(sys, opts, argv)
	case "summary":
		dir, wrapped, err := parseList("summary", "dir", args[1:])
		if err != nil {
			return usage(sys.stderr)
		}
		return runSummary(sys.stderr, dir, wrapped)
	case "version":
		fmt.Fprintln(sys.stderr, version)
		return 0
	}
	return usage(sys.stderr)
}

func main() {
	os.Exit(dispatch(hostSystem(), os.Args[1:]))
}
