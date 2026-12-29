// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakeRoots creates proc and cgroup roots with the given files (paths
// relative to the roots, e.g., `proc/self/cgroup`, `cgroup/cpu.stat`).
func fakeRoots(t *testing.T, files map[string]string) roots {
	t.Helper()
	base := t.TempDir()
	for name, content := range files {
		path := filepath.Join(base, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return roots{proc: filepath.Join(base, "proc"), cgroup: filepath.Join(base, "cgroup")}
}

// A container's cgroup in a private cgroup namespace, with every file.
var containerFiles = map[string]string{
	"proc/self/cgroup":     "0::/\n",
	"cgroup/cgroup.procs":  "1\n42\n",
	"cgroup/cpu.stat":      "usage_usec 10120000\nuser_usec 9800000\nsystem_usec 320000\nnr_periods 0\n",
	"cgroup/memory.peak":   "734003200\n",
	"cgroup/memory.events": "low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\noom_group_kill 0\n",
	"cgroup/io.stat": "8:0 rbytes=1048576 wbytes=4096 rios=10 wios=1 dbytes=0 dios=0\n" +
		"253:0 rbytes=1 wbytes=2 rios=1 wios=1 dbytes=0 dios=0\n",
	"cgroup/memory.max": "2147483648\n",
	"cgroup/cpu.max":    "150000 100000\n",
}

// with copies the container's files with changes; an empty value removes a
// file.
func with(changes map[string]string) map[string]string {
	files := map[string]string{}
	for name, content := range containerFiles {
		files[name] = content
	}
	for name, content := range changes {
		if content == "" {
			delete(files, name)
		} else {
			files[name] = content
		}
	}
	return files
}

func TestReadCgroupReadsAllCounters(t *testing.T) {
	stats, ok := readCgroup(fakeRoots(t, containerFiles), 42)
	if !ok {
		t.Fatal("cgroup not read")
	}
	if stats.cpuUsec != 10120000 || stats.userUsec != 9800000 || stats.systemUsec != 320000 {
		t.Errorf("CPU = %+v", stats)
	}
	checks := map[string]struct {
		got  *uint64
		want uint64
	}{
		"memory.peak": {stats.memoryPeak, 734003200},
		"oom_kill":    {stats.oomKills, 1},
		"rbytes":      {stats.ioRead, 1048577},
		"wbytes":      {stats.ioWrite, 4098},
		"memory.max":  {stats.memoryLimit, 2147483648},
	}
	for name, check := range checks {
		if check.got == nil || *check.got != check.want {
			t.Errorf("%s = %v, want %d", name, check.got, check.want)
		}
	}
	if stats.cpuLimit == nil || *stats.cpuLimit != 1_500_000 {
		t.Errorf("cpu.max = %v, want 1.5 cores", stats.cpuLimit)
	}
}

func TestReadCgroupInNestedPath(t *testing.T) {
	files := map[string]string{
		"proc/self/cgroup":                     "0::/kubepods/pod1/c1\n",
		"cgroup/kubepods/pod1/c1/cpu.stat":     containerFiles["cgroup/cpu.stat"],
		"cgroup/kubepods/pod1/c1/cgroup.procs": "42\n",
	}
	stats, ok := readCgroup(fakeRoots(t, files), 42)
	if !ok || stats.cpuUsec != 10120000 {
		t.Fatalf("nested cgroup not read: %+v, %v", stats, ok)
	}
	if stats.memoryPeak != nil || stats.oomKills != nil || stats.ioRead != nil ||
		stats.ioWrite != nil || stats.memoryLimit != nil || stats.cpuLimit != nil {
		t.Errorf("missing files gave values: %+v", stats)
	}
}

func TestReadCgroupOmitsUnlimitedAndMalformed(t *testing.T) {
	cases := []struct {
		changes    map[string]string
		withMemory bool
	}{
		{map[string]string{"cgroup/memory.max": "max\n", "cgroup/cpu.max": "max 100000\n"}, false},
		{map[string]string{"cgroup/memory.max": "x\n", "cgroup/cpu.max": "1 0\n"}, false},
		{map[string]string{"cgroup/cpu.max": "100000\n"}, true},
		{map[string]string{"cgroup/cpu.max": "99999999999999 100000\n"}, true},
	}
	for _, c := range cases {
		stats, ok := readCgroup(fakeRoots(t, with(c.changes)), 42)
		if !ok || (stats.memoryLimit != nil) != c.withMemory || stats.cpuLimit != nil {
			t.Errorf("%v: limits %v, %v", c.changes, stats.memoryLimit, stats.cpuLimit)
		}
	}
}

func TestReadCgroupSkipsMissingKeys(t *testing.T) {
	stats, ok := readCgroup(fakeRoots(t, with(map[string]string{
		"cgroup/memory.events": "oom 0\nodd line here\n",
		"cgroup/io.stat":       "\n",
	})), 42)
	if !ok || stats.oomKills != nil || stats.ioRead != nil || stats.ioWrite != nil {
		t.Errorf("stats = %+v, %v", stats, ok)
	}
	stats, ok = readCgroup(fakeRoots(t, with(map[string]string{
		"cgroup/io.stat": "8:0 rbytes=x wbytes=5 other\n",
	})), 42)
	if !ok || stats.ioRead == nil || *stats.ioRead != 0 || *stats.ioWrite != 5 {
		t.Errorf("io.stat with odd fields: %v %v", stats.ioRead, stats.ioWrite)
	}
}

func TestReadCgroupGuardFallsBack(t *testing.T) {
	cases := map[string]map[string]string{
		"cgroup v1":           {"proc/self/cgroup": "12:memory:/docker/x\n0::/\n"},
		"cgroup v1 only":      {"proc/self/cgroup": "12:memory:/docker/x\n"},
		"no proc file":        {"proc/self/cgroup": ""},
		"outside namespace":   {"proc/self/cgroup": "0::/../other\n"},
		"relative":            {"proc/self/cgroup": "0::other\n"},
		"no cpu.stat":         {"cgroup/cpu.stat": ""},
		"no cgroup.procs":     {"cgroup/cgroup.procs": ""},
		"not in cgroup.procs": {"cgroup/cgroup.procs": "1\n420\n"},
		"no usage_usec":       {"cgroup/cpu.stat": "user_usec 1\nsystem_usec 1\n"},
		"no user_usec":        {"cgroup/cpu.stat": "usage_usec 1\nsystem_usec 1\n"},
		"no system_usec":      {"cgroup/cpu.stat": "usage_usec 1\nuser_usec 1\n"},
		"cpu.stat too large":  {"cgroup/cpu.stat": strings.Repeat("x", maxFile+1)},
	}
	for name, changes := range cases {
		if stats, ok := readCgroup(fakeRoots(t, with(changes)), 42); ok {
			t.Errorf("%s: read %+v, want fallback", name, stats)
		}
	}
}

func TestReadCgroupUnreadableCPUStat(t *testing.T) {
	r := fakeRoots(t, with(map[string]string{"cgroup/cpu.stat": ""}))
	// A directory named cpu.stat exists, but can't be read as a file
	if err := os.Mkdir(filepath.Join(r.cgroup, "cpu.stat"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, ok := readCgroup(r, 42); ok {
		t.Error("unreadable cpu.stat accepted")
	}
}
