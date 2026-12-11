// Package job implements the Patchplan reservation and result protocol.
// The host adapter must serialize calls to a given journal.
package job

import (
	"context"
	"errors"
	"regexp"
	"time"
)

var idPattern = regexp.MustCompile(`^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$`)
var reservationPattern = regexp.MustCompile(`^[a-f0-9]{32}$`)

type Offer struct {
	ID          string   `json:"id"`
	Reservation string   `json:"reservation"`
	Action      string   `json:"action"`
	Packages    []string `json:"packages"`
	Excluded    []string `json:"excluded"`
	Deadline    int64    `json:"deadline"`
}

type Result struct {
	ID            string `json:"id"`
	State         string `json:"state"`
	Message       string `json:"message"`
	Installed     string `json:"installed,omitempty"`
	PackageOutput string `json:"packageOutput,omitempty"`
	Reboot        bool   `json:"reboot,omitempty"`
}

type entry struct {
	Offer   Offer  `json:"offer"`
	Phase   string `json:"phase"`
	Boot    string `json:"boot,omitempty"`
	Started int64  `json:"started,omitempty"`
	Result  Result `json:"result,omitempty"`
}

type Server interface {
	Claim(context.Context, Offer) (bool, error)
	Report(context.Context, Result) error
}

type Host interface {
	Execute(context.Context, Offer) (Result, error)
	BootID(context.Context) (string, error)
	RequestRestart(context.Context) error
}

type Engine struct {
	Server  Server
	Host    Host
	Journal string
	Channel string
	Now     func() time.Time
}

// Run finishes or resumes one journaled job before considering a new offer.
// A transport error leaves the current journal intact for the next run.
func (e Engine) Run(ctx context.Context, offer *Offer) error {
	current, err := load(e.Journal)
	if err != nil {
		return err
	}
	if current == nil {
		if offer == nil {
			return nil
		}
		current = &entry{Offer: *offer, Phase: "claiming"}
	}
	if !idPattern.MatchString(current.Offer.ID) ||
		!reservationPattern.MatchString(current.Offer.Reservation) ||
		(current.Offer.Action != e.Channel && !(e.Channel == "windows-update" && current.Offer.Action == "reboot")) {
		return errors.New("invalid or incompatible job in Windows agent journal")
	}
	switch current.Phase {
	case "claiming":
		return e.claimAndRun(ctx, current)
	case "executing":
		return e.finish(ctx, current, outcome("unknown", "Installation was interrupted. Request a fresh inventory to verify the result."))
	case "reboot":
		return e.verifyRestart(ctx, current)
	case "result":
		if current.Result.ID != current.Offer.ID || current.Result.Message == "" {
			return errors.New("invalid saved Windows job result")
		}
		return e.publish(ctx, current.Result)
	default:
		return errors.New("unrecognized Windows agent journal phase")
	}
}

func (e Engine) claimAndRun(ctx context.Context, current *entry) error {
	if err := save(e.Journal, current); err != nil {
		return err
	}
	accepted, err := e.Server.Claim(ctx, current.Offer)
	if err != nil {
		return err
	}
	if !accepted {
		return clear(e.Journal)
	}
	if e.Now().UnixMilli() >= current.Offer.Deadline {
		return e.finish(ctx, current, outcome("action", "The maintenance start window expired."))
	}
	if current.Offer.Action == "reboot" {
		return e.restart(ctx, current)
	}
	current.Phase = "executing"
	if err := save(e.Journal, current); err != nil {
		return err
	}
	result, err := e.Host.Execute(ctx, current.Offer)
	if err != nil {
		result = outcome("unknown", "The installation outcome could not be determined. Request a fresh inventory.")
	}
	return e.finish(ctx, current, result)
}

func (e Engine) restart(ctx context.Context, current *entry) error {
	boot, err := e.Host.BootID(ctx)
	if err != nil || boot == "" {
		return e.finish(ctx, current, outcome("action", "Could not read the boot identity before requesting a restart."))
	}
	current.Phase, current.Boot, current.Started = "reboot", boot, e.Now().UnixMilli()
	if err := save(e.Journal, current); err != nil {
		return err
	}
	if err := e.Host.RequestRestart(ctx); err != nil {
		return e.finish(ctx, current, outcome("unknown", "The restart request could not be confirmed."))
	}
	return nil
}

func (e Engine) verifyRestart(ctx context.Context, current *entry) error {
	if current.Boot == "" || current.Started <= 0 {
		return errors.New("invalid saved Windows restart evidence")
	}
	boot, err := e.Host.BootID(ctx)
	if err == nil && boot != "" && boot != current.Boot {
		return e.finish(ctx, current, outcome("verified", "A new boot identity was observed."))
	}
	if e.Now().UnixMilli()-current.Started >= (10*time.Minute).Milliseconds() {
		return e.finish(ctx, current, outcome("unknown", "A restart could not be verified within ten minutes."))
	}
	return err
}

func outcome(state, message string) Result {
	return Result{State: state, Message: message}
}

func (e Engine) finish(ctx context.Context, current *entry, result Result) error {
	result.ID = current.Offer.ID
	current.Phase, current.Result = "result", result
	if err := save(e.Journal, current); err != nil {
		return err
	}
	return e.publish(ctx, result)
}

func (e Engine) publish(ctx context.Context, result Result) error {
	if err := e.Server.Report(ctx, result); err != nil {
		return err
	}
	return clear(e.Journal)
}
