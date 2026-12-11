package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strconv"
	"syscall"
	"unsafe"
)

var advapi = syscall.NewLazyDLL("advapi32.dll")
var enumKey = advapi.NewProc("RegEnumKeyExW")

const readOnly = syscall.KEY_READ

type evidence struct {
	Platform string      `json:"platform"`
	Product  string      `json:"product"`
	Build    string      `json:"build"`
	Apps     [][3]string `json:"apps"`
}

func open(parent syscall.Handle, path string, access uint32) (syscall.Handle, error) {
	name, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	var key syscall.Handle
	err = syscall.RegOpenKeyEx(parent, name, 0, access, &key)
	return key, err
}

func value(key syscall.Handle, name string) (string, error) {
	p, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return "", err
	}
	var buffer [512]uint16
	size := uint32(len(buffer) * 2)
	var kind uint32
	err = syscall.RegQueryValueEx(key, p, nil, &kind, (*byte)(unsafe.Pointer(&buffer[0])), &size)
	if err != nil {
		return "", err
	}
	switch kind {
	case syscall.REG_SZ:
		return syscall.UTF16ToString(buffer[:size/2]), nil
	case syscall.REG_DWORD:
		if size == 4 {
			return strconv.FormatUint(uint64(uint32(buffer[0])|uint32(buffer[1])<<16), 10), nil
		}
	}
	return "", errors.New("unexpected registry value type")
}

func app(parent syscall.Handle, name string) ([3]string, error) {
	key, err := open(parent, name, readOnly)
	if err != nil {
		return [3]string{}, err
	}
	defer syscall.RegCloseKey(key)
	publisher, _ := value(key, "Publisher")
	display, _ := value(key, "DisplayName")
	version, _ := value(key, "DisplayVersion")
	return [3]string{publisher, display, version}, nil
}

func apps(root syscall.Handle, prefix string, view uint32, add func([3]string)) error {
	key, err := open(root, prefix+`SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall`, readOnly|view)
	if errors.Is(err, syscall.ERROR_FILE_NOT_FOUND) {
		return nil
	}
	if err != nil {
		return err
	}
	defer syscall.RegCloseKey(key)
	for index := uintptr(0); ; index++ {
		var name [256]uint16
		length := uint32(len(name))
		status, _, _ := enumKey.Call(uintptr(key), index, uintptr(unsafe.Pointer(&name[0])),
			uintptr(unsafe.Pointer(&length)), 0, 0, 0, 0)
		if status == 259 { // ERROR_NO_MORE_ITEMS
			return nil
		}
		if status != 0 {
			return syscall.Errno(status)
		}
		row, err := app(key, syscall.UTF16ToString(name[:length]))
		if err != nil {
			return err
		}
		if row[1] != "" {
			add(row)
		}
	}
}

func collect() (evidence, error) {
	result := evidence{Platform: "windows", Apps: make([][3]string, 0)}
	key, err := open(syscall.HKEY_LOCAL_MACHINE, `SOFTWARE\Microsoft\Windows NT\CurrentVersion`, readOnly|syscall.KEY_WOW64_64KEY)
	if err != nil {
		return result, err
	}
	defer syscall.RegCloseKey(key)
	result.Product, err = value(key, "EditionID")
	if err != nil {
		return result, err
	}
	build, err := value(key, "CurrentBuildNumber")
	if err != nil {
		return result, err
	}
	revision, err := value(key, "UBR")
	if err != nil {
		return result, err
	}
	result.Build = build + "." + revision
	for _, view := range []uint32{syscall.KEY_WOW64_64KEY, syscall.KEY_WOW64_32KEY} {
		if err := apps(syscall.HKEY_LOCAL_MACHINE, "", view, func(row [3]string) { result.Apps = append(result.Apps, row) }); err != nil {
			return result, err
		}
	}
	return result, nil
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--check-runtime" {
		fmt.Println("patchplan-windows-go:1")
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "--run-job" {
		if err := runJob(os.Args[2:]); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) != 2 || os.Args[1] != "--evidence" {
		fmt.Fprintln(os.Stderr, "Usage: patchplan-windows-inventory --evidence")
		os.Exit(2)
	}
	result, err := collect()
	if err == nil {
		err = json.NewEncoder(os.Stdout).Encode(result)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
