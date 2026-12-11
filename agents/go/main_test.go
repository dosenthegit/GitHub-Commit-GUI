package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"testing"
	"unicode/utf8"
)

func TestDebianVersionCompare(t *testing.T) {
	cases := []struct {
		left, right string
		want        int
	}{
		{"1:1.0-1", "1.0-99", 1},
		{"1.0~rc1-1", "1.0-1", -1},
		{"1.0-2", "1.0-1", 1},
		{"1.0-1", "1.0-1", 0},
		{"1.0-1ubuntu1", "1.0-1", 1},
	}
	for _, tc := range cases {
		if got := debianVersionCompare(tc.left, tc.right); got != tc.want {
			t.Errorf("debianVersionCompare(%q, %q) = %d, want %d", tc.left, tc.right, got, tc.want)
		}
	}
}

func TestAgentConfigMustBePrivateRegularRootFile(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("root ownership is a deployment invariant; CI executes this test as root")
	}
	dir := t.TempDir()
	path := filepath.Join(dir, "runner.json")
	if err := os.WriteFile(path, []byte(`{"token":"secret"}`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := validateConfigFile(path); err != nil {
		t.Fatalf("private root-owned config rejected: %v", err)
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if err := validateConfigFile(path); err == nil {
		t.Fatal("world-readable agent config was accepted")
	}
	if err := os.Chmod(path, 0600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(dir, "runner-link.json")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if err := validateConfigFile(link); err == nil {
		t.Fatal("symlinked agent config was accepted")
	}
	info, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	if stat, ok := info.Sys().(*syscall.Stat_t); !ok || stat.Uid != 0 {
		t.Fatal("test config is not root-owned")
	}
}

func TestVersionIsNewerUsesNumericComponents(t *testing.T) {
	for _, tc := range []struct {
		candidate, current string
		want               bool
	}{
		{"2.0.10", "2.0.9", true},
		{"2.1.0", "2.0.99", true},
		{"2.0.9", "2.0.10", false},
		{"2.0.10", "2.0.10", false},
		{"2.0.x", "2.0.9", false},
	} {
		if got := versionIsNewer(tc.candidate, tc.current); got != tc.want {
			t.Errorf("versionIsNewer(%q, %q) = %v, want %v", tc.candidate, tc.current, got, tc.want)
		}
	}
}

func TestInvalidPendingJournalCanBePreservedWithoutBlockingTheAgent(t *testing.T) {
	path := filepath.Join(t.TempDir(), "pending.json")
	contents := []byte("{truncated journal")
	if err := os.WriteFile(path, contents, 0600); err != nil {
		t.Fatal(err)
	}
	if err := quarantineJournal(path); err != nil {
		t.Fatalf("quarantine invalid journal: %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("invalid journal still blocks the agent")
	}
	archives, err := filepath.Glob(path + ".invalid-*")
	if err != nil || len(archives) != 1 {
		t.Fatalf("preserved journal archives = %v, error = %v", archives, err)
	}
	archived, err := os.ReadFile(archives[0])
	if err != nil || string(archived) != string(contents) {
		t.Fatalf("preserved journal contents = %q, error = %v", archived, err)
	}
}

func TestZypperSettingReplacementIsScopedToMain(t *testing.T) {
	input := "[main]\nlocksfile.path = /etc/zypp/locks\n\n[repo]\nlocksfile.path = leave-me\n"
	got := replaceZypperSetting(input, "locksfile.path", "/tmp/private-locks")
	if value := zypperSetting(got, "locksfile.path"); value != "/tmp/private-locks" {
		t.Fatalf("main setting = %q, want private path", value)
	}
	if !strings.Contains(got, "[repo]\nlocksfile.path = leave-me") {
		t.Fatalf("non-main section changed: %q", got)
	}
}

func TestTrimInventoryMarksTypedPackageSectionsPartial(t *testing.T) {
	rows := make([]installedPackage, 10000)
	for i := range rows {
		rows[i] = installedPackage{Name: fmt.Sprintf("%s-%d", strings.Repeat("pkg", 40), i), Installed: "1.0", Comparison: "unknown"}
	}
	snapshot := inventory{InstalledPackages: map[string]any{"state": "ok", "total": len(rows), "rows": rows}}
	trimInventory(&snapshot)
	if !snapshot.Truncated {
		t.Fatal("oversized inventory was not marked truncated")
	}
	section := snapshot.InstalledPackages
	if section["state"] != "partial" {
		t.Fatalf("installed package state = %v, want partial", section["state"])
	}
	trimmed, ok := section["rows"].([]installedPackage)
	if !ok || len(trimmed) == 0 || len(trimmed) >= len(rows) {
		t.Fatalf("typed inventory rows were not trimmed: type %T, length %d", section["rows"], len(trimmed))
	}
}

func TestLimitReportTextKeepsUTF8AndCapsPayload(t *testing.T) {
	input := strings.Repeat("package → updated\n", 2000)
	got := limitReportText(input, 15000)
	if len(got) > 15000 {
		t.Fatalf("limited report is %d bytes, over 15000", len(got))
	}
	if !utf8.ValidString(got) {
		t.Fatal("limited report contains invalid UTF-8")
	}
	if !strings.HasSuffix(got, "... (truncated)") {
		t.Fatal("limited report does not disclose truncation")
	}
}

func TestCommandOutputBufferCapsButDrainsLargeOutput(t *testing.T) {
	buffer := boundedCommandOutput{limit: 5}
	if n, err := buffer.Write([]byte("1234")); err != nil || n != 4 {
		t.Fatalf("first write = %d, %v", n, err)
	}
	if n, err := buffer.Write([]byte("56789")); err != nil || n != 5 {
		t.Fatalf("overflow write = %d, %v", n, err)
	}
	if got := buffer.String(); got != "12345" {
		t.Fatalf("captured output = %q, want bounded prefix", got)
	}
	if !buffer.overflow {
		t.Fatal("output overflow was not reported")
	}
}

func TestContainerResourceCaps(t *testing.T) {
	for _, tc := range []struct {
		logical int
		quota, period int64
		want int
	}{
		{8, 50000, 100000, 1},
		{8, 200000, 100000, 2},
		{8, -1, 100000, 8},
		{0, 100000, 100000, 1},
	} {
		if got := capCPUCount(tc.logical, tc.quota, tc.period); got != tc.want {
			t.Errorf("capCPUCount(%d, %d, %d) = %d, want %d", tc.logical, tc.quota, tc.period, got, tc.want)
		}
	}
	const gib = uint64(1 << 30)
	if got := capMemorySize(16*gib, 4*gib); got != 4*gib { t.Errorf("container memory = %d, want %d", got, 4*gib) }
	if got := capMemorySize(16*gib, 32*gib); got != 16*gib { t.Errorf("unbounded host memory = %d, want %d", got, 16*gib) }
	if got := capMemorySize(0, 4*gib); got != 4*gib { t.Errorf("memory with unreadable host total = %d, want %d", got, 4*gib) }
}

func TestCgroupDirectoriesIncludeNestedLimitsAndRejectOutOfMountPaths(t *testing.T) {
	dirs := cgroupDirs("/sys/fs/cgroup", "/", "/system.slice/patchplan.service")
	want := []string{
		"/sys/fs/cgroup/system.slice/patchplan.service",
		"/sys/fs/cgroup/system.slice",
		"/sys/fs/cgroup",
	}
	if fmt.Sprint(dirs) != fmt.Sprint(want) {
		t.Fatalf("cgroup directories = %v, want %v", dirs, want)
	}
	if got := cgroupDirs("/sys/fs/cgroup/container", "/container-a", "/container-b/child"); len(got) != 0 {
		t.Fatalf("cgroup path outside mount root was accepted: %v", got)
	}
}

func TestPackageQueryOutputIsNotLimitedToJobLogSize(t *testing.T) {
	file := filepath.Join(t.TempDir(), "packages")
	data := "linux-image-6.8.0-155-generic\t1\n" + strings.Repeat("ordinary-package\t1\n", 500)
	if err := os.WriteFile(file, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	output, err := runCommand([]string{"cat", file}, 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if output != strings.TrimSuffix(data, "\n") {
		t.Fatalf("package query returned %d bytes, want %d", len(output), len(data)-1)
	}
	log := packageLog(output)
	if !strings.HasPrefix(log, "[Earlier output omitted]") || len(log) >= len(output) {
		t.Fatal("job log should retain a bounded excerpt")
	}
}
