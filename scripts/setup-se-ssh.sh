#!/usr/bin/env bash
set -euo pipefail

die() {
    echo "$*" >&2
    exit 1
}

fingerprint() {
    if [[ $1 == *.pub ]]; then
        /usr/bin/ssh-keygen -lf "$1"
    else
        /usr/bin/ssh-keygen -y -P '' -f "$1" | /usr/bin/ssh-keygen -lf -
    fi | awk 'NR == 1 {print $2}'
}

identity_fingerprint() {
    awk -v prot="$1" '$1 == "p-256-ne" && $3 == prot && $4 == "ssh-" prot {print $2}' <<<"$identities"
}

umask 077
ssh_dir=$HOME/.ssh
mkdir -p "$ssh_dir"
work=$ssh_dir/.setup-se-ssh
mkdir "$work"
trap 'rm -rf -- "$work"' EXIT
cd "$work"

identities=$(/usr/sbin/sc_auth list-ctk-identities -t ssh)
for prot in bio none; do
    if [[ -z $(identity_fingerprint "$prot") ]]; then
        /usr/sbin/sc_auth create-ctk-identity -l "ssh-$prot" -k p-256-ne -t "$prot"
    fi
done
identities=$(/usr/sbin/sc_auth list-ctk-identities -t ssh)

# Some macOS versions use the same filename for all resident keys.
# Save each colliding pair before allowing ssh-keygen to write the next one.
SSH_ASKPASS=/usr/bin/true SSH_ASKPASS_REQUIRE=force /usr/bin/expect -f - <<'EXPECT'
    set timeout 30
    set collisions 0
    spawn -noecho /usr/bin/ssh-keygen -w /usr/lib/ssh-keychain.dylib -K -N ""
    expect {
        -re {(id_ecdsa_sk_rk[^/\r\n]*) already exists\.\r?\nOverwrite \(y/n\)\? $} {
            set key $expect_out(1,string)
            set saved collision-[incr collisions]
            file rename -- $key $saved
            file rename -- $key.pub $saved.pub
            send -- "y\r"
            exp_continue
        }
        timeout { puts stderr "Timed out exporting Secure Enclave SSH keys"; exit 1 }
        eof { exit [lindex [wait] 3] }
    }
EXPECT

shopt -s nullglob
for spec in bio:id_ecdsa_sk none:id_ecdsa_sk_none; do
    prot=${spec%%:*}
    name=${spec#*:}
    wanted=$(identity_fingerprint "$prot")
    [[ $wanted == SHA256:* && $wanted != *$'\n'* ]] || die "Expected one Secure Enclave identity named ssh-$prot"
    for pub in id_ecdsa_sk_rk*.pub collision-*.pub; do
        if [[ $(fingerprint "$pub") == "$wanted" ]]; then
            mv "${pub%.pub}" "$name"
            mv "$pub" "$name.pub"
            break
        fi
    done
    [[ -s $name && -s $name.pub ]] || die "Could not export the Secure Enclave identity ssh-$prot"
    for file in "$name" "$name.pub"; do
        path=$ssh_dir/$file
        if [[ -e $path || -L $path ]]; then
            [[ -f $path && $(fingerprint "$path") == "$wanted" ]] || die "Existing SSH key differs: $path"
        fi
    done
done
for file in id_ecdsa_sk{,_none}{,.pub}; do
    [[ -e $ssh_dir/$file ]] || ln "$file" "$ssh_dir/$file"
done
chezmoi apply "$ssh_dir/config"

[[ ${1:-false} == true ]] || exit 0
public_key=$ssh_dir/id_ecdsa_sk_none.pub
if ! command -v gh >/dev/null 2>&1; then
    echo "GitHub registration skipped because gh is unavailable. The public key is at $public_key." >&2
    exit 0
fi
export GH_HOST=github.com
read -r _ key _ <"$public_key"
registered=$(gh api --paginate user/keys --jq '.[] | .key | split(" ")[1]')
if ! grep -Fx "$key" <<<"$registered" >/dev/null; then
    gh ssh-key add "$public_key" -t "$(scutil --get ComputerName) Secure Enclave (none)"
fi
