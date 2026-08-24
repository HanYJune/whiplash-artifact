savedcmd_msg_gt.mod := printf '%s\n'   msg_gt.o | awk '!x[$$0]++ { print("./"$$0) }' > msg_gt.mod
