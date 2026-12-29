// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

func TestMicrosMarshal(t *testing.T) {
	cases := map[Micros]string{
		0:          "0",
		3_000_000:  "3",
		10_120_000: "10.12",
		12_503_000: "12.503",
		1:          "0.000001",
		999_999:    "0.999999",
	}
	for value, want := range cases {
		got, err := json.Marshal(value)
		if err != nil || string(got) != want {
			t.Errorf("Marshal(%d) = %s, %v; want %s", value, got, err, want)
		}
	}
}

func TestMicrosUnmarshal(t *testing.T) {
	valid := map[string]Micros{
		"0": 0, "3": 3_000_000, "10.12": 10_120_000, "0.000001": 1,
		"9223372036854": 9_223_372_036_854_000_000,
	}
	for text, want := range valid {
		var got Micros
		if err := json.Unmarshal([]byte(text), &got); err != nil || got != want {
			t.Errorf("Unmarshal(%s) = %d, %v; want %d", text, got, err, want)
		}
	}
	for _, text := range []string{
		"-1", "1e3", "1.", ".5", "0.0000001", `"1"`, "9223372036855", "1.2.3",
		"99999999999999999999",
	} {
		var got Micros
		if err := json.Unmarshal([]byte(text), &got); err == nil {
			t.Errorf("Unmarshal(%s) = %d, want an error", text, got)
		}
	}
	// Not valid JSON numbers, so only reachable directly
	for _, text := range []string{"", ".", ".5", "5."} {
		var got Micros
		if err := got.UnmarshalJSON([]byte(text)); err == nil {
			t.Errorf("UnmarshalJSON(%q) = %d, want an error", text, got)
		}
	}
}

// full builds an executor record with every field.
func full() Record {
	executor, code := 1, 0
	wall, cpu, user, kernel, cores := Micros(12_503_000), Micros(10_120_000),
		Micros(9_800_000), Micros(320_000), Micros(2_000_000)
	peak, rss, read, write, oom, limit := uint64(734003200), uint64(612368384),
		uint64(1048576), uint64(0), uint64(0), uint64(2147483648)
	return Record{
		V: 1, Kind: kindExecutor, Executor: &executor, Method: methodCgroup2,
		ExitCode: &code, WallSeconds: &wall, CPUSeconds: &cpu,
		CPUUserSeconds: &user, CPUSystemSeconds: &kernel,
		MemoryPeakBytes: &peak, MaxRSSBytes: &rss, IOReadBytes: &read,
		IOWriteBytes: &write, OOMKills: &oom, MemoryLimitBytes: &limit,
		CPULimitCores: &cores, Collector: version,
	}
}

func TestMarkerMatchesContractExample(t *testing.T) {
	want := `TES-USAGE/1 {"v":1,"kind":"executor","executor":1,"method":"cgroup2",` +
		`"exit_code":0,"wall_seconds":12.503,"cpu_seconds":10.12,` +
		`"cpu_user_seconds":9.8,"cpu_system_seconds":0.32,` +
		`"memory_peak_bytes":734003200,"max_rss_bytes":612368384,` +
		`"io_read_bytes":1048576,"io_write_bytes":0,"oom_kills":0,` +
		`"memory_limit_bytes":2147483648,"cpu_limit_cores":2,"collector":"` +
		version + `"}`
	if got := string(marker(full())); got != want {
		t.Errorf("marker =\n%s\nwant\n%s", got, want)
	}
}

func TestMarkerSizeLimit(t *testing.T) {
	record := full()
	base := len(marker(record))
	record.Collector += strings.Repeat("x", maxRecord-base)
	if got := marker(record); len(got) != maxRecord {
		t.Errorf("marker of exactly %d bytes has %d", maxRecord, len(got))
	}
	record.Collector += "x"
	if got := marker(record); got != nil {
		t.Errorf("marker above %d bytes: %d bytes, want none", maxRecord, len(got))
	}
	if got := encode(record); got != nil {
		t.Errorf("JSON above the limit: %d bytes, want none", len(got))
	}
	if got := markerBlock(record); len(got) != 0 {
		t.Errorf("block of a too large marker: %q, want empty", got)
	}
}

func TestMarkerBlock(t *testing.T) {
	first, second := full(), full()
	executor := 2
	second.Executor = &executor
	block := string(markerBlock(first, second))
	want := "\n" + string(marker(first)) + "\n" + string(marker(second)) + "\n"
	if block != want {
		t.Errorf("block = %q, want %q", block, want)
	}
	if got := markerBlock(); len(got) != 0 {
		t.Errorf("block of no records = %q", got)
	}
}

func TestDecodeExecutor(t *testing.T) {
	data := encode(full())
	record, err := decodeExecutor(data, 1)
	if err != nil || !bytes.Equal(encode(record), data) {
		t.Fatalf("decodeExecutor = %+v, %v", record, err)
	}
	minimal := `{"v":1,"kind":"executor","executor":3,"method":"rusage","exit_code":137,"collector":"0"}`
	if _, err := decodeExecutor([]byte(minimal), 3); err != nil {
		t.Errorf("minimal record refused: %v", err)
	}
	invalid := []string{
		minimal[:len(minimal)-1],
		minimal + "{}",
		minimal + " x",
		strings.Replace(minimal, `"v":1`, `"v":2`, 1),
		strings.Replace(minimal, `"executor","executor":3`, `"summary","executor":3`, 1),
		strings.Replace(minimal, `"executor":3`, `"executor":4`, 1),
		strings.Replace(minimal, `"executor":3,`, ``, 1),
		strings.Replace(minimal, `"rusage"`, `"psutil"`, 1),
		strings.Replace(minimal, `"exit_code":137,`, ``, 1),
		strings.Replace(minimal, `"collector":"0"`, `"collector":""`, 1),
		strings.Replace(minimal, `"v":1`, `"v":1,"command":"secret"`, 1),
		strings.Replace(minimal, `"v":1`, `"v":1,"wrapped":[1]`, 1),
		strings.Replace(minimal, `"v":1`, `"v":1,"cpu_seconds":-1`, 1),
		strings.Replace(minimal, `"v":1`, `"v":1,"max_rss_bytes":1.5`, 1),
		`[]`,
		``,
		minimal + strings.Repeat(" ", maxRecord),
	}
	for _, text := range invalid {
		if _, err := decodeExecutor([]byte(text), 3); err == nil {
			t.Errorf("decodeExecutor accepted %q", text)
		}
	}
}
