package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	"github.com/dosenthegit/patchplan/agents/windows/job"
)

type worker struct {
	powerShell string
	config     string
	runner     string
}

func (w worker) call(ctx context.Context, operation string, input, output any) error {
	payload, err := json.Marshal(input)
	if err != nil {
		return err
	}
	timeout := 45 * time.Second
	if operation == "execute" {
		timeout = 6 * time.Hour
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	command := exec.CommandContext(ctx, w.powerShell, "-NoLogo", "-NoProfile", "-NonInteractive",
		"-File", w.runner, "-Config", w.config, "-GoWorker", operation)
	command.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	command.WaitDelay = 5 * time.Second
	command.Stdin = bytes.NewReader(payload)
	data, err := command.Output()
	if ctx.Err() == context.DeadlineExceeded {
		return fmt.Errorf("Windows adapter operation %s timed out", operation)
	}
	if err != nil {
		return fmt.Errorf("Windows adapter operation %s failed: %w", operation, err)
	}
	if err := json.Unmarshal(data, output); err != nil {
		return fmt.Errorf("Windows adapter operation %s returned invalid JSON: %w", operation, err)
	}
	return nil
}

func (w worker) Claim(ctx context.Context, offer job.Offer) (bool, error) {
	var reply struct {
		Accepted *bool
	}
	err := w.call(ctx, "claim", offer, &reply)
	if err != nil {
		return false, err
	}
	if reply.Accepted == nil {
		return false, errors.New("missing reservation confirmation")
	}
	return *reply.Accepted, nil
}

func (w worker) Report(ctx context.Context, result job.Result) error {
	var reply struct {
		OK bool
	}
	if err := w.call(ctx, "report", result, &reply); err != nil {
		return err
	}
	if !reply.OK {
		return errors.New("missing result confirmation")
	}
	return nil
}

func (w worker) Execute(ctx context.Context, offer job.Offer) (job.Result, error) {
	var result job.Result
	err := w.call(ctx, "execute", offer, &result)
	return result, err
}

func (w worker) BootID(ctx context.Context) (string, error) {
	var boot string
	err := w.call(ctx, "boot", nil, &boot)
	return boot, err
}

func (w worker) RequestRestart(ctx context.Context) error {
	var requested bool
	if err := w.call(ctx, "reboot", nil, &requested); err != nil {
		return err
	}
	if !requested {
		return errors.New("Windows rejected the restart request")
	}
	return nil
}

func runJob(args []string) error {
	if len(args) != 4 {
		return errors.New("expected PowerShell, runner, configuration and channel")
	}
	adapter := worker{powerShell: args[0], runner: args[1], config: args[2]}
	dir := filepath.Dir(adapter.config)
	lockPath, err := syscall.UTF16PtrFromString(filepath.Join(dir, "go-job.lock"))
	if err != nil {
		return err
	}
	lock, err := syscall.CreateFile(lockPath, syscall.GENERIC_READ|syscall.GENERIC_WRITE, 0, nil,
		syscall.OPEN_ALWAYS, syscall.FILE_ATTRIBUTE_NORMAL, 0)
	if err != nil {
		return fmt.Errorf("could not lock the Windows job journal: %w", err)
	}
	defer syscall.CloseHandle(lock)
	engine := job.Engine{Server: adapter, Host: adapter, Channel: args[3],
		Journal: filepath.Join(dir, "pending-go.json"), Now: time.Now}
	var offer *job.Offer
	if err := json.NewDecoder(io.LimitReader(os.Stdin, 64*1024)).Decode(&offer); err != nil {
		return err
	}
	return engine.Run(context.Background(), offer)
}
