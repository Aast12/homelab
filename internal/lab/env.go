package lab

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"github.com/joho/godotenv"
)

var substKey = regexp.MustCompile(`^[A-Z0-9_]+$`)

// Env holds the values of k8s/cluster.env.
type Env struct {
	file map[string]string
}

// LoadEnv reads k8s/cluster.env under the repository root.
func LoadEnv(root string) (*Env, error) {
	data, err := os.ReadFile(filepath.Join(root, "k8s", "cluster.env"))
	if os.IsNotExist(err) {
		return nil, fmt.Errorf("no k8s/cluster.env: copy k8s/cluster.env.example and fill it in")
	}
	if err != nil {
		return nil, err
	}
	return ParseEnv(data)
}

// ParseEnv parses cluster.env text the way a shell sources it: KEY=value
// lines, an optional export prefix, quotes, comments, the last duplicate wins.
func ParseEnv(data []byte) (*Env, error) {
	data = bytes.ReplaceAll(data, []byte("\r\n"), []byte("\n"))
	m, err := godotenv.Unmarshal(string(data))
	if err != nil {
		return nil, fmt.Errorf("k8s/cluster.env: %w", err)
	}
	return &Env{file: m}, nil
}

// Get returns a value from cluster.env, else from the process environment.
func (e *Env) Get(key string) string {
	if v, ok := e.file[key]; ok {
		return v
	}
	return os.Getenv(key)
}

// Need fails when any of the keys has no value.
func (e *Env) Need(keys ...string) error {
	for _, k := range keys {
		if e.Get(k) == "" {
			return fmt.Errorf("set %s in k8s/cluster.env", k)
		}
	}
	return nil
}

// SubstVars returns the values manifests may use as $NAME or ${NAME}: every
// upper-case key of cluster.env except K3S_TOKEN, plus the Infisical project
// and environment with their defaults.
func (e *Env) SubstVars() map[string]string {
	vars := map[string]string{}
	for k := range e.file {
		if substKey.MatchString(k) && !strings.Contains(k, "K3S_TOKEN") {
			vars[k] = e.file[k]
		}
	}
	for k, def := range map[string]string{"INFISICAL_PROJECT_SLUG": "homelab", "INFISICAL_ENV": "prod"} {
		v := e.Get(k)
		if v == "" {
			v = def
		}
		vars[k] = v
	}
	return vars
}

// Names returns the variable names sorted, for display.
func Names(vars map[string]string) []string {
	names := make([]string, 0, len(vars))
	for k := range vars {
		names = append(names, k)
	}
	sort.Strings(names)
	return names
}

func isNameStart(c byte) bool {
	return c == '_' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

func isNameChar(c byte) bool { return isNameStart(c) || c >= '0' && c <= '9' }

// Substitute replaces $NAME and ${NAME} for the names in vars, like envsubst
// with a variable list; every other $ text is left as it is.
func Substitute(in []byte, vars map[string]string) []byte {
	var out bytes.Buffer
	out.Grow(len(in))
	for i := 0; i < len(in); {
		c := in[i]
		if c != '$' {
			out.WriteByte(c)
			i++
			continue
		}
		j, braced := i+1, false
		if j < len(in) && in[j] == '{' {
			braced = true
			j++
		}
		if j >= len(in) || !isNameStart(in[j]) {
			out.WriteByte(c)
			i++
			continue
		}
		k := j
		for k < len(in) && isNameChar(in[k]) {
			k++
		}
		end := k
		if braced {
			if k >= len(in) || in[k] != '}' {
				out.WriteByte(c)
				i++
				continue
			}
			end = k + 1
		}
		if v, ok := vars[string(in[j:k])]; ok {
			out.WriteString(v)
		} else {
			out.Write(in[i:end])
		}
		i = end
	}
	return out.Bytes()
}
