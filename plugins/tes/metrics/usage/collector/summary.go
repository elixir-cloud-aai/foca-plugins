// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"io"
	"os"
	"path/filepath"
	"strconv"
	"syscall"
)

// readRecord reads the JSON file of an executor (at most maxRecord bytes,
// strictly; links are not followed).
func readRecord(dir string, executor int) (Record, bool) {
	name := filepath.Join(dir, strconv.Itoa(executor)+".json")
	file, err := os.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return Record{}, false
	}
	defer file.Close()
	if info, err := file.Stat(); err != nil || !info.Mode().IsRegular() {
		return Record{}, false
	}
	data, err := io.ReadAll(io.LimitReader(file, maxRecord+1))
	if err != nil {
		return Record{}, false
	}
	record, err := decodeExecutor(data, executor)
	return record, err == nil
}

// runSummary prints, on standard error, one summary marker per wrapped
// executor whose JSON file it could read; missing or invalid files are
// left out. Always 0.
func runSummary(stderr io.Writer, dir string, wrapped []int) int {
	records := make([]Record, 0, len(wrapped))
	for _, executor := range wrapped {
		if record, ok := readRecord(dir, executor); ok {
			record.Kind = kindSummary
			records = append(records, record)
		}
	}
	_, _ = stderr.Write(markerBlock(records...))
	return 0
}
