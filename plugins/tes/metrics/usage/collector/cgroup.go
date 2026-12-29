// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"bufio"
	"bytes"
	"io"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
)

// Maximum size of a cgroup or proc file that the collector reads, in bytes
// (`io.stat` has one line per block device).
const maxFile = 1 << 20

// Roots of the proc and cgroup v2 file systems; tests use directories of
// their own.
type roots struct {
	proc   string
	cgroup string
}

// The roots in a container.
var systemRoots = roots{proc: "/proc", cgroup: "/sys/fs/cgroup"}

// cgroupStats are the counters of the container's own cgroup v2; optional
// counters are nil if their file or key is missing.
type cgroupStats struct {
	cpuUsec, userUsec, systemUsec uint64
	memoryPeak                    *uint64
	oomKills                      *uint64
	ioRead, ioWrite               *uint64
	memoryLimit                   *uint64
	cpuLimit                      *Micros
}

// readFile reads a file of at most maxFile bytes.
func readFile(name string) ([]byte, error) {
	file, err := os.Open(name)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, maxFile+1))
	if err != nil {
		return nil, err
	}
	if len(data) > maxFile {
		return nil, io.ErrShortBuffer
	}
	return data, nil
}

// ownCgroup finds the directory of the process's own cgroup v2, if it can
// be read safely: `/proc/self/cgroup` has the single cgroup v2 line
// `0::<path>` (no cgroup v1 hierarchies), the path has no `..` (it does if
// the cgroup is outside the cgroup namespace), the directory has
// `cpu.stat`, and its `cgroup.procs` lists the process. The last check
// keeps the collector from reading a cgroup that isn't the container's own
// (e.g., the host's root cgroup mounted into the container).
func ownCgroup(r roots, pid int) (string, bool) {
	data, err := readFile(filepath.Join(r.proc, "self", "cgroup"))
	if err != nil {
		return "", false
	}
	lines := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
	if len(lines) != 1 || !strings.HasPrefix(lines[0], "0::/") {
		return "", false
	}
	cgroupPath := strings.TrimPrefix(lines[0], "0::")
	for _, part := range strings.Split(cgroupPath, "/") {
		if part == ".." {
			return "", false
		}
	}
	dir := filepath.Join(r.cgroup, path.Clean(cgroupPath))
	if _, err := os.Stat(filepath.Join(dir, "cpu.stat")); err != nil {
		return "", false
	}
	procs, err := readFile(filepath.Join(dir, "cgroup.procs"))
	if err != nil {
		return "", false
	}
	own := strconv.Itoa(pid)
	for _, line := range strings.Fields(string(procs)) {
		if line == own {
			return dir, true
		}
	}
	return "", false
}

// keyValues reads the `<key> <value>` lines of a flat-keyed file (e.g.,
// `cpu.stat`, `memory.events`) as unsigned integers; other lines are
// skipped.
func keyValues(data []byte) map[string]uint64 {
	values := map[string]uint64{}
	scanner := bufio.NewScanner(bytes.NewReader(data))
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) != 2 {
			continue
		}
		if value, err := strconv.ParseUint(fields[1], 10, 64); err == nil {
			values[fields[0]] = value
		}
	}
	return values
}

// readUint reads a file that holds one unsigned integer; nil if it is
// missing, `max` or anything else.
func readUint(name string) *uint64 {
	data, err := readFile(name)
	if err != nil {
		return nil
	}
	value, err := strconv.ParseUint(strings.TrimSpace(string(data)), 10, 64)
	if err != nil {
		return nil
	}
	return &value
}

// readIO sums `rbytes` and `wbytes` of `io.stat` over all devices; nil if
// the file is missing or has no device lines.
func readIO(name string) (read, write *uint64) {
	data, err := readFile(name)
	if err != nil {
		return nil, nil
	}
	var reads, writes uint64
	devices := 0
	for _, line := range strings.Split(string(data), "\n") {
		fields := strings.Fields(line)
		if len(fields) < 2 {
			continue
		}
		devices++
		for _, field := range fields[1:] {
			key, value, found := strings.Cut(field, "=")
			number, err := strconv.ParseUint(value, 10, 64)
			if !found || err != nil {
				continue
			}
			switch key {
			case "rbytes":
				reads += number
			case "wbytes":
				writes += number
			}
		}
	}
	if devices == 0 {
		return nil, nil
	}
	return &reads, &writes
}

// readCPUMax reads `cpu.max` (`<quota> <period>` in microseconds) as cores;
// nil if unlimited (`max`), missing or malformed.
func readCPUMax(name string) *Micros {
	data, err := readFile(name)
	if err != nil {
		return nil
	}
	fields := strings.Fields(string(data))
	if len(fields) != 2 {
		return nil
	}
	quota, errQuota := strconv.ParseUint(fields[0], 10, 64)
	period, errPeriod := strconv.ParseUint(fields[1], 10, 64)
	if errQuota != nil || errPeriod != nil || period == 0 || quota > 1<<40 {
		return nil
	}
	cores := Micros(quota * 1e6 / period)
	return &cores
}

// readCgroup reads the counters of the process's own cgroup v2 (cf.
// ownCgroup); false if there is no usable one, or `cpu.stat` lacks
// `usage_usec`, `user_usec` or `system_usec`.
func readCgroup(r roots, pid int) (cgroupStats, bool) {
	dir, ok := ownCgroup(r, pid)
	if !ok {
		return cgroupStats{}, false
	}
	data, err := readFile(filepath.Join(dir, "cpu.stat"))
	if err != nil {
		return cgroupStats{}, false
	}
	cpu := keyValues(data)
	usage, okUsage := cpu["usage_usec"]
	user, okUser := cpu["user_usec"]
	system, okSystem := cpu["system_usec"]
	if !okUsage || !okUser || !okSystem {
		return cgroupStats{}, false
	}
	stats := cgroupStats{cpuUsec: usage, userUsec: user, systemUsec: system}
	stats.memoryPeak = readUint(filepath.Join(dir, "memory.peak"))
	if events, err := readFile(filepath.Join(dir, "memory.events")); err == nil {
		if value, found := keyValues(events)["oom_kill"]; found {
			stats.oomKills = &value
		}
	}
	stats.ioRead, stats.ioWrite = readIO(filepath.Join(dir, "io.stat"))
	stats.memoryLimit = readUint(filepath.Join(dir, "memory.max"))
	stats.cpuLimit = readCPUMax(filepath.Join(dir, "cpu.max"))
	return stats, true
}
