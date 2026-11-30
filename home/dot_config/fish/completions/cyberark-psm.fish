function __cyberark_psm_transfer
    set -l token (commandline -ct | string unescape)
    cyberark-psm _complete $argv -- "$token" 2>/dev/null
end

set -l commands config search connect safes cp browse ls
complete -c cyberark-psm -n "not __fish_seen_subcommand_from $commands" -f -a "$commands"
complete -c cyberark-psm -n '__fish_seen_subcommand_from cp' -s r -l recursive -d 'Copy directories'
complete -c cyberark-psm -n '__fish_seen_subcommand_from cp' -a '(__cyberark_psm_transfer --copy)'
complete -c cyberark-psm -n '__fish_seen_subcommand_from cp; and string match -qr "^[^/:]+:" -- (commandline -ct)' -f
complete -c cyberark-psm -n '__fish_seen_subcommand_from browse ls' -f -a '(__cyberark_psm_transfer)'
complete -c cyberark-psm -n '__fish_seen_subcommand_from config' -l transfer-host -r -d 'Set transfer SSH alias'
complete -c cyberark-psm -n '__fish_seen_subcommand_from config' -l transfer-password-cmd -r -d 'Set SSH password command'
