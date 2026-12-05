# Linux desktop policy before the bundled runtime is available. Output data only.
proxy_linux() (
  set -f
  pl_url=$1 pl_scheme=${1%%:*}
  pl_kde=${XDG_CONFIG_HOME:-$HOME/.config}/kioslaverc
  pl_mode= pl_server= pl_ignore= pl_reverse= pl_pac= pl_route=
  if command -v gsettings >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
    pl_mode=$(timeout -k 1 3 gsettings get org.gnome.system.proxy mode 2>/dev/null) || pl_mode=
  fi
  case ${XDG_CURRENT_DESKTOP:-}:$pl_mode in
    *GNOME*:*|*gnome*:*) pl_use_kde= ;;
    *KDE*:*|*kde*:*|*:|*:"'none'") pl_use_kde=1 ;;
    *) pl_use_kde= ;;
  esac
  if [ -n "$pl_use_kde" ] && [ -r "$pl_kde" ]; then
    pl_setting() {
      awk -v wanted="$1" '
        /^\[/ { group = $0 == "[Proxy Settings]" }
        group && index($0, wanted "=") == 1 { value = substr($0, length(wanted)+2) }
        END { print value }
      ' "$pl_kde"
    }
    case $(pl_setting ProxyType) in
      0|4) pl_mode="'none'" ;;
      1) pl_mode=kde-manual
         pl_server=$(pl_setting "${pl_scheme}Proxy")
         pl_ignore=$(pl_setting NoProxyFor)
         pl_reverse=$(pl_setting ReversedException) ;;
      2) pl_mode=auto; pl_pac=$(pl_setting 'Proxy Config Script') ;;
      3) pl_mode=wpad ;;
    esac
  fi
  case "$pl_mode" in
    "'manual'")
      pl_host=$(timeout -k 1 3 gsettings get "org.gnome.system.proxy.$pl_scheme" host 2>/dev/null) || pl_host=
      pl_host=${pl_host#\'}; pl_host=${pl_host%\'}
      pl_port=$(timeout -k 1 3 gsettings get "org.gnome.system.proxy.$pl_scheme" port 2>/dev/null) || pl_port=
      pl_ignore=$(timeout -k 1 3 gsettings get org.gnome.system.proxy ignore-hosts 2>/dev/null) || pl_ignore=
      pl_ignore=$(printf '%s' "$pl_ignore" | tr -d "[]'")
      case "$pl_host" in \[*\]) ;; *:*) pl_host="[$pl_host]" ;; esac
      if [ -n "$pl_host" ]; then pl_server="http://$pl_host:$pl_port"; fi ;;
    kde-manual)
      # KDE stores its optional port after a space.
      pl_server=$(printf '%s' "$pl_server" | sed 's/  *\([0-9][0-9]*\)$/:\1/') ;;
    "'auto'")
      pl_pac=$(timeout -k 1 3 gsettings get org.gnome.system.proxy autoconfig-url 2>/dev/null) || pl_pac=
      pl_pac=${pl_pac#\'}; pl_pac=${pl_pac%\'}
      pl_mode=auto ;;
    auto|wpad) ;;
    *) printf 'DIRECT\n'; exit ;;
  esac
  if [ "$pl_mode" = auto ] || [ "$pl_mode" = wpad ]; then
    if command -v gjs >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
      pl_route=$(printf '%s\n' "$pl_url" | timeout -k 1 6 gjs -c '
        const Gio = imports.gi.Gio;
        const input = new Gio.DataInputStream({base_stream: new Gio.UnixInputStream({fd: 0})});
        const resolver = Gio.ProxyResolver.get_default();
        if (resolver.constructor.name.includes("Dummy")) imports.system.exit(1);
        const [url] = input.read_line_utf8(null);
        print(resolver.lookup(url, null)[0] || "");
      ' 2>/dev/null) || pl_route=
    fi
    if [ "${pl_route:-}" = direct:// ]; then
      # A missing explicit script can look like DIRECT to a desktop provider.
      case "$pl_pac" in
        *[!a-zA-Z0-9:/?@.%_~\&=+#,\[\]-]*) printf 'FAILED\n'; exit ;;
        http://*|https://*)
          printf 'url = "%s"\n' "$pl_pac" | "${CURL:-curl}" -q --proto '=http,https' --noproxy '*' -fsS \
            --connect-timeout 3 --max-time 5 --max-filesize 1048576 -o /dev/null --config - 2>/dev/null ||
            { printf 'FAILED\n'; exit; } ;;
        "") [ "$pl_mode" = wpad ] || { printf 'FAILED\n'; exit; } ;;
        *) printf 'FAILED\n'; exit ;;
      esac
      printf 'DIRECT\n'; exit
    fi
    [ -n "${pl_route:-}" ] || { printf 'FAILED\n'; exit; }
    pl_server=$pl_route
  fi
  pl_target=${pl_url#*://}; pl_target=${pl_target%%/*}
  case "$pl_target" in \[*\]*) pl_target=${pl_target#\[}; pl_target=${pl_target%%\]*} ;;
    *) pl_target=${pl_target%%:*} ;; esac
  pl_match=
  IFS=', 	'
  for pl_name in $pl_ignore; do
    pl_suffix=${pl_name#\*.}; pl_suffix=${pl_suffix#.}
    case "$pl_target" in "$pl_suffix"|*."$pl_suffix") pl_match=1; break ;; esac
    if [ "$pl_name" = '*' ]; then pl_match=1; break; fi
    case "$pl_name" in */*) # IPv4 CIDR in GNOME's default bypass list.
      if awk -v host="$pl_target" -v block="$pl_name" '
        function ip(s, a, i, n) {
          if (split(s,a,".") != 4) return -1
          for (i=1;i<=4;i++) {
            if (a[i] !~ /^[0-9]+$/ || a[i]>255) return -1
            n=n*256+a[i]
          }
          return n
        }
        BEGIN {
          split(block,c,"/"); h=ip(host); b=ip(c[1])
          if (h<0 || b<0 || c[2]!~/^[0-9]+$/ || c[2]>32) exit 1
          d=2^(32-c[2]); exit int(h/d)!=int(b/d)
        }
      '; then pl_match=1; break; fi ;;
    esac
  done
  if [ "$pl_reverse" = true ] || [ "$pl_reverse" = 1 ]; then
    if [ -z "$pl_match" ]; then printf 'DIRECT\n'; exit; fi
  elif [ -n "$pl_match" ]; then
    printf 'DIRECT\n'; exit
  fi
  if [ -z "$pl_server" ]; then printf 'DIRECT\n'; exit; fi
  case "$pl_server" in *://*) ;; *) pl_server="http://$pl_server" ;; esac
  # Do not accept credentials, metacharacters, paths, or multiple entries as an endpoint.
  if printf '%s\n' "$pl_server" | LC_ALL=C awk '
    NR == 1 && /^(https?|socks4|socks5h?):\/\/([a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\]):[0-9]+$/ {
      address=$0; sub(/^.*:/,"",address); port=address+0; valid=(port>0 && port<=65535)
    }
    END { exit !(NR==1 && valid) }
  '; then
    case "$pl_server" in socks5://*) pl_server="socks5h://${pl_server#*://}" ;; esac
    printf '%s\n' "$pl_server"
  else
    printf 'FAILED\n'
  fi
)
