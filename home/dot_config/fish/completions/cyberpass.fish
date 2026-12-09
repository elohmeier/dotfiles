function __cyberpass_entries
    cyberpass ls --flat 2>/dev/null
end

set -l cmds ls find platforms show info insert edit
complete -c cyberpass -f
complete -c cyberpass -l help -d 'Show help'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a ls -d 'List entries'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a find -d 'Find entries by name'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a platforms -d 'List platforms'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a show -d 'Show entry'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a info -d 'Show entry metadata as JSON'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a insert -d 'Create entry'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a edit -d 'Edit entry in $EDITOR'
complete -c cyberpass -n "not __fish_seen_subcommand_from $cmds" -a '(__cyberpass_entries)'
complete -c cyberpass -n "__fish_seen_subcommand_from show info edit" -a '(__cyberpass_entries)'
complete -c cyberpass -n "__fish_seen_subcommand_from ls" -a '(__cyberpass_entries | string replace -r "/.*" "/" | sort -u)'
complete -c cyberpass -n "not __fish_seen_subcommand_from ls find platforms info insert edit" -s c -l clip -d 'Copy password to clipboard'
complete -c cyberpass -n "not __fish_seen_subcommand_from ls find platforms info insert" -s r -l reason -r -d 'Reason for password access'
complete -c cyberpass -n "__fish_seen_subcommand_from insert" -s p -l platform -r -d 'CyberArk platform ID'
