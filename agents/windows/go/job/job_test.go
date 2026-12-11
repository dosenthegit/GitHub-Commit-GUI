package job

import (
	"context"
	"errors"
	"path/filepath"
	"testing"
	"time"
)

type fake struct {
	claims, installs, reboots int
	claimError, reportError   error
	reports                  []Result
	boot                     string
}

func (f *fake) Claim(context.Context, Offer) (bool, error) {
	f.claims++
	return true, f.claimError
}

func (f *fake) Report(_ context.Context, result Result) error {
	f.reports = append(f.reports, result)
	return f.reportError
}

func (f *fake) Execute(context.Context, Offer) (Result, error) {
	f.installs++
	return outcome("installed", "Installed"), nil
}

func (f *fake) BootID(context.Context) (string, error) {
	return f.boot, nil
}

func (f *fake) RequestRestart(context.Context) error {
	f.reboots++
	return nil
}

func fixture(t *testing.T, action string) (Engine, *fake, *Offer) {
	t.Helper()
	now := time.Unix(1_800_000_000, 0)
	f := &fake{boot: "original"}
	e := Engine{Server: f, Host: f, Journal: filepath.Join(t.TempDir(), "job.json"),
		Channel: "windows-update", Now: func() time.Time { return now }}
	return e, f, &Offer{ID: "12345678-1234-1234-1234-123456789012",
		Reservation: "0123456789abcdef0123456789abcdef",
		Action: action, Deadline: now.Add(time.Minute).UnixMilli()}
}

func TestClaimAndResultCanBeRetriedWithoutInstallingTwice(t *testing.T) {
	e, f, offer := fixture(t, "windows-update")
	lost := errors.New("connection lost")
	f.claimError = lost
	if err := e.Run(context.Background(), offer); !errors.Is(err, lost) || f.installs != 0 {
		t.Fatalf("claim failure: %v, installs %d", err, f.installs)
	}
	f.claimError, f.reportError = nil, lost
	if err := e.Run(context.Background(), nil); !errors.Is(err, lost) || f.installs != 1 {
		t.Fatalf("report failure: %v, installs %d", err, f.installs)
	}
	f.reportError = nil
	if err := e.Run(context.Background(), nil); err != nil || f.installs != 1 ||
		len(f.reports) != 2 || f.reports[0] != f.reports[1] {
		t.Fatalf("report replay: %v, installs %d, reports %+v", err, f.installs, f.reports)
	}
}

func TestInterruptedInstallIsNotExecutedAgain(t *testing.T) {
	e, f, offer := fixture(t, "windows-update")
	if err := save(e.Journal, &entry{Offer: *offer, Phase: "executing"}); err != nil {
		t.Fatal(err)
	}
	if err := e.Run(context.Background(), nil); err != nil || f.installs != 0 ||
		len(f.reports) != 1 || f.reports[0].State != "unknown" {
		t.Fatalf("install recovery: %v, installs %d, reports %+v", err, f.installs, f.reports)
	}
}

func TestRestartWaitsForNewBootIdentity(t *testing.T) {
	e, f, offer := fixture(t, "reboot")
	if err := e.Run(context.Background(), offer); err != nil {
		t.Fatal(err)
	}
	if err := e.Run(context.Background(), nil); err != nil || len(f.reports) != 0 {
		t.Fatalf("premature restart result: %v, reports %+v", err, f.reports)
	}
	f.boot = "new"
	if err := e.Run(context.Background(), nil); err != nil || f.reboots != 1 ||
		len(f.reports) != 1 || f.reports[0].State != "verified" {
		t.Fatalf("restart verification: %v, restarts %d, reports %+v", err, f.reboots, f.reports)
	}
}

func TestExpiredStartWindowNeverInstalls(t *testing.T) {
	e, f, offer := fixture(t, "windows-update")
	offer.Deadline = e.Now().UnixMilli()
	if err := e.Run(context.Background(), offer); err != nil || f.installs != 0 ||
		len(f.reports) != 1 || f.reports[0].State != "action" {
		t.Fatalf("expired offer: %v, installs %d, reports %+v", err, f.installs, f.reports)
	}
}
