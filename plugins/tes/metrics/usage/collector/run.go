// Copyright ELIXIR On-Cloud. Licensed under the Apache License, Version 2.0.

package main

import (
	"errors"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"
)

// Exit codes of commands that can't be started, as container runtimes and
// shells use them.
const (
	exitCollector     = 125
	exitNotExecutable = 126
	exitNotFound      = 127
)

// prSetChildSubreaper is `PR_SET_CHILD_SUBREAPER` of prctl(2).
const prSetChildSubreaper = 36

// Signals forwarded to the command; as PID 1 of a container, the collector
// would otherwise ignore them (no default handlers for PID 1).
var forwarded = []os.Signal{
	syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP, syscall.SIGQUIT,
	syscall.SIGUSR1, syscall.SIGUSR2, syscall.SIGWINCH,
}

// runOptions are the options of `tes-usage run`.
type runOptions struct {
	executor int
	out      string
	noMarker bool
}

// system holds what `run` takes from the operating system, so that tests
// can replace it.
type system struct {
	roots     roots
	pid       int
	stderr    io.Writer
	rusage    func() (syscall.Rusage, error)
	subreap   func() error
	waitChild func(pid int) (syscall.WaitStatus, error)
}

// childrenRusage gets the resource usage of all children that were waited
// for (`RUSAGE_CHILDREN`).
func childrenRusage() (syscall.Rusage, error) {
	var usage syscall.Rusage
	err := syscall.Getrusage(syscall.RUSAGE_CHILDREN, &usage)
	return usage, err
}

// becomeSubreaper makes the process the child subreaper of its
// descendants, so that orphans are reparented to it and reaped.
func becomeSubreaper() error {
	_, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, prSetChildSubreaper, 1, 0)
	if errno != 0 {
		return errno
	}
	return nil
}

// reap waits for children until the given one exits, reaping the others
// (orphans reparented to the collector), and gets its status.
func reap(pid int) (syscall.WaitStatus, error) {
	for {
		var status syscall.WaitStatus
		got, err := syscall.Wait4(-1, &status, 0, nil)
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		if err != nil {
			return 0, err
		}
		if got == pid {
			return status, nil
		}
	}
}

// The operating system of the process.
func hostSystem() system {
	return system{
		roots:     systemRoots,
		pid:       os.Getpid(),
		stderr:    os.Stderr,
		rusage:    childrenRusage,
		subreap:   becomeSubreaper,
		waitChild: reap,
	}
}

// exitCode gets the exit code of a command as the collector exits with it:
// its exit status, or 128+N if signal N killed it.
func exitCode(status syscall.WaitStatus) int {
	if status.Signaled() {
		return 128 + int(status.Signal())
	}
	return status.ExitStatus()
}

// startError maps an error of starting a command to its exit code: 127 if
// the program doesn't exist, else 126.
func startError(err error) int {
	if errors.Is(err, exec.ErrNotFound) || errors.Is(err, fs.ErrNotExist) {
		return exitNotFound
	}
	return exitNotExecutable
}

// timeval gets a time of rusage in millionths of seconds.
func timeval(value syscall.Timeval) Micros {
	return Micros(uint64(value.Sec)*1e6 + uint64(value.Usec))
}

// measure builds the executor record: the container's cgroup v2 counters if
// it has a usable cgroup (method `cgroup2`), else the CPU time of the
// reaped children (method `rusage`); the peak RSS of the largest child
// always.
func measure(sys system, executor, code int, wall *Micros) Record {
	record := Record{
		V: 1, Kind: kindExecutor, Executor: &executor, ExitCode: &code,
		WallSeconds: wall, Collector: version,
	}
	usage, errUsage := sys.rusage()
	if errUsage == nil {
		rss := uint64(usage.Maxrss) * 1024
		record.MaxRSSBytes = &rss
	}
	if stats, ok := readCgroup(sys.roots, sys.pid); ok {
		cpu := Micros(stats.cpuUsec)
		user := Micros(stats.userUsec)
		kernel := Micros(stats.systemUsec)
		record.Method = methodCgroup2
		record.CPUSeconds, record.CPUUserSeconds, record.CPUSystemSeconds = &cpu, &user, &kernel
		record.MemoryPeakBytes = stats.memoryPeak
		record.IOReadBytes, record.IOWriteBytes = stats.ioRead, stats.ioWrite
		record.OOMKills = stats.oomKills
		record.MemoryLimitBytes = stats.memoryLimit
		record.CPULimitCores = stats.cpuLimit
		return record
	}
	record.Method = methodRusage
	if errUsage == nil {
		user, kernel := timeval(usage.Utime), timeval(usage.Stime)
		cpu := user + kernel
		record.CPUSeconds, record.CPUUserSeconds, record.CPUSystemSeconds = &cpu, &user, &kernel
	}
	return record
}

// writeRecord writes the executor's JSON file: only to a regular file or a
// new one, without following a link or blocking on a FIFO.
func writeRecord(path string, data []byte) error {
	file, err := os.OpenFile(
		path, os.O_WRONLY|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o644,
	)
	if err != nil {
		return err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return errNotRegular
	}
	if err := file.Truncate(0); err != nil {
		return err
	}
	_, err = file.Write(data)
	return err
}

// errNotRegular: the record's path is no regular file.
var errNotRegular = errors.New("not a regular file")

// report writes the executor's JSON file and, unless `--no-marker`, its
// marker on standard error. If the file can't be written, it says so on
// standard error first (in one line, without the path): with
// `--no-marker`, nothing else says so.
func report(sys system, opts runOptions, record Record) {
	if data := encode(record); data == nil || writeRecord(opts.out, data) != nil {
		_, _ = io.WriteString(sys.stderr, "tes-usage: usage record not written\n")
	}
	if !opts.noMarker {
		_, _ = sys.stderr.Write(markerBlock(record))
	}
}

// run runs a command as a child with the collector's standard streams,
// working directory and environment, forwards signals to it, measures it
// when it exits, reports the measurement, and returns its exit code (126
// or 127 if it can't be started; 125, without a record, if the collector
// loses track of it). It first removes the executor's JSON file of an
// earlier attempt, so that a summary never repeats a stale record. Never
// reads or reports the command's arguments, environment or file names.
func run(sys system, opts runOptions, argv []string) int {
	// A link or a file is removed, not followed; errors are left to report
	_ = os.Remove(opts.out)
	if sys.pid != 1 {
		// Without it, orphans go to PID 1, and their usage after the
		// command's exit is missing from rusage (not from cgroup counters)
		_ = sys.subreap()
	}
	signals := make(chan os.Signal, 16)
	signal.Notify(signals, forwarded...)
	defer signal.Stop(signals)

	program, err := exec.LookPath(argv[0])
	if err != nil && !errors.Is(err, exec.ErrDot) {
		code := startError(err)
		_, _ = io.WriteString(sys.stderr, "tes-usage: command can't be started\n")
		report(sys, opts, measure(sys, opts.executor, code, nil))
		return code
	}
	started := time.Now()
	process, err := os.StartProcess(program, argv, &os.ProcAttr{
		Files: []*os.File{os.Stdin, os.Stdout, os.Stderr},
		Env:   os.Environ(),
	})
	if err != nil {
		code := startError(err)
		_, _ = io.WriteString(sys.stderr, "tes-usage: command can't be started\n")
		report(sys, opts, measure(sys, opts.executor, code, nil))
		return code
	}
	done := make(chan struct{})
	defer close(done)
	go func() {
		for {
			select {
			case sig := <-signals:
				_ = process.Signal(sig)
			case <-done:
				return
			}
		}
	}()
	status, err := sys.waitChild(process.Pid)
	wall := Micros(time.Since(started).Microseconds())
	if err != nil {
		// The command's exit status is unknown: no record
		_, _ = io.WriteString(sys.stderr, "tes-usage: lost track of the command\n")
		return exitCollector
	}
	code := exitCode(status)
	report(sys, opts, measure(sys, opts.executor, code, &wall))
	return code
}
