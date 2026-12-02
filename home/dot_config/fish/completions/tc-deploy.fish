complete -c tc-deploy -f -a '(env _TC_DEPLOY_COMPLETE=fish_complete COMP_WORDS=(commandline -cp) COMP_CWORD=(commandline -t) tc-deploy | string replace -r "^plain," "")'
