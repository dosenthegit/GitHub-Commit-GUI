//go:build !windows

package job

import "os"

func replace(source, target string) error {
	return os.Rename(source, target)
}
