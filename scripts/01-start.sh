#!/bin/bash

# Source common variables and functions
source /scripts/02-common.sh

#!/bin/bash

source /scripts/02-common.sh

# Run installation scripts with error checking
for script in 03-install-mono.sh 04-install-mt5.sh 05-install-python.sh 06-install-libraries.sh 07-start-wine-flask.sh; do
    log_message "INFO" "Running /scripts/$script"
    if ! /scripts/$script; then
        log_message "ERROR" "Script $script failed"
        exit 1
    fi
done

# Keep the script running
tail -f /dev/null
