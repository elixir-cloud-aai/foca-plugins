// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
)

// Version of the collector, as the markers report it (`collector`). The
// same as the version of the plugin (`../pyproject.toml`; a test of the
// plugin checks this), bumped in its release pull request.
const version = "0.1.0"

// Prefix of a marker line (contract `usage.v1`, marker version 1).
const markerPrefix = "TES-USAGE/1 "

// Maximum size of a marker line (prefix and JSON object, without the
// newlines around it) and of an executor's JSON file, in bytes.
const maxRecord = 4096

// Kinds of records.
const (
	kindSetup    = "setup"
	kindExecutor = "executor"
	kindSummary  = "summary"
)

// Methods of measurement.
const (
	methodCgroup2 = "cgroup2"
	methodRusage  = "rusage"
)

// Micros is a non-negative decimal number with at most 6 fractional digits
// (seconds or cores), held exactly as millionths and written as a JSON
// number without exponent or trailing zeros (e.g., `12.5`, `3`).
type Micros uint64

// MarshalJSON writes the number, e.g., `10.12` for 10120000 millionths.
func (m Micros) MarshalJSON() ([]byte, error) {
	whole, frac := uint64(m)/1e6, uint64(m)%1e6
	if frac == 0 {
		return []byte(strconv.FormatUint(whole, 10)), nil
	}
	digits := strings.TrimRight(fmt.Sprintf("%06d", frac), "0")
	return []byte(strconv.FormatUint(whole, 10) + "." + digits), nil
}

// UnmarshalJSON reads a number as written by MarshalJSON; others (negative,
// with an exponent, more than 6 fractional digits, too large) are refused.
func (m *Micros) UnmarshalJSON(data []byte) error {
	text := string(data)
	whole, frac, dotted := strings.Cut(text, ".")
	if !digitsOnly(whole) || (dotted && (!digitsOnly(frac) || len(frac) > 6)) {
		return fmt.Errorf("invalid decimal %q", text)
	}
	value, err := strconv.ParseUint(whole, 10, 64)
	if err != nil || value > maxWhole {
		return fmt.Errorf("invalid decimal %q", text)
	}
	fraction := uint64(0)
	if dotted {
		fraction, _ = strconv.ParseUint(frac+strings.Repeat("0", 6-len(frac)), 10, 64)
	}
	*m = Micros(value*1e6 + fraction)
	return nil
}

// maxWhole is the largest whole part of a Micros value read from JSON.
const maxWhole = uint64(1<<63) / 1_000_000

// digitsOnly tells whether a string is a non-empty run of ASCII digits.
func digitsOnly(text string) bool {
	if text == "" {
		return false
	}
	for _, char := range text {
		if char < '0' || char > '9' {
			return false
		}
	}
	return true
}

// Record is the JSON object of a marker line and of an executor's JSON file
// (contract `usage.v1`): optional fields are pointers, absent when unknown
// (never zero for unknown).
type Record struct {
	V                int     `json:"v"`
	Kind             string  `json:"kind"`
	Executor         *int    `json:"executor,omitempty"`
	Wrapped          []int   `json:"wrapped,omitempty"`
	Method           string  `json:"method,omitempty"`
	ExitCode         *int    `json:"exit_code,omitempty"`
	WallSeconds      *Micros `json:"wall_seconds,omitempty"`
	CPUSeconds       *Micros `json:"cpu_seconds,omitempty"`
	CPUUserSeconds   *Micros `json:"cpu_user_seconds,omitempty"`
	CPUSystemSeconds *Micros `json:"cpu_system_seconds,omitempty"`
	MemoryPeakBytes  *uint64 `json:"memory_peak_bytes,omitempty"`
	MaxRSSBytes      *uint64 `json:"max_rss_bytes,omitempty"`
	IOReadBytes      *uint64 `json:"io_read_bytes,omitempty"`
	IOWriteBytes     *uint64 `json:"io_write_bytes,omitempty"`
	OOMKills         *uint64 `json:"oom_kills,omitempty"`
	MemoryLimitBytes *uint64 `json:"memory_limit_bytes,omitempty"`
	CPULimitCores    *Micros `json:"cpu_limit_cores,omitempty"`
	Collector        string  `json:"collector"`
}

// encode gets the compact JSON object of a record, or nil if it would be
// larger than maxRecord with the marker prefix.
func encode(record Record) []byte {
	data, err := json.Marshal(record)
	if err != nil || len(markerPrefix)+len(data) > maxRecord {
		return nil
	}
	return data
}

// marker gets the marker line of a record (prefix and JSON object, without
// newlines), or nil if it would be larger than maxRecord.
func marker(record Record) []byte {
	data := encode(record)
	if data == nil {
		return nil
	}
	return append([]byte(markerPrefix), data...)
}

// markerBlock gets the markers of records as one block to write at once: a
// newline before the first (earlier output may not end with one) and one
// after each, so that the markers are consecutive lines at the end of the
// output. Records whose markers would be too large are left out; no
// records, no output.
func markerBlock(records ...Record) []byte {
	var block bytes.Buffer
	for _, record := range records {
		line := marker(record)
		if line == nil {
			continue
		}
		if block.Len() == 0 {
			block.WriteByte('\n')
		}
		block.Write(line)
		block.WriteByte('\n')
	}
	return block.Bytes()
}

// errInvalid marks a JSON file that is not an executor record.
var errInvalid = errors.New("invalid executor record")

// decodeExecutor reads an executor's JSON file strictly: one JSON object
// with the members of Record only and nothing after it, version 1, kind
// `executor` for the given executor, a known method, an exit code and a
// collector version.
func decodeExecutor(data []byte, executor int) (Record, error) {
	if len(data) > maxRecord {
		return Record{}, errInvalid
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	var record Record
	if err := decoder.Decode(&record); err != nil {
		return Record{}, errInvalid
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return Record{}, errInvalid
	}
	valid := record.V == 1 && record.Kind == kindExecutor &&
		record.Executor != nil && *record.Executor == executor &&
		record.Wrapped == nil &&
		(record.Method == methodCgroup2 || record.Method == methodRusage) &&
		record.ExitCode != nil && record.Collector != ""
	if !valid {
		return Record{}, errInvalid
	}
	return record, nil
}
