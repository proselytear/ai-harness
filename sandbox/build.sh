#!/bin/sh
set -eu
mkdir /tmp/app
cd /tmp/app
tar -xf -
cp /opt/base/pom.xml .
if [ "$#" -eq 1 ]; then
    mvn -B -ntp -o -Dmaven.repo.local=/repo -Duser.home=/tmp \
        -Dtest="$1" -Dsurefire.failIfNoSpecifiedTests=true test > /tmp/build.log 2>&1 || exit 20
    exit 0
fi
mvn -B -ntp -o -Dmaven.repo.local=/repo -Duser.home=/tmp verify > /tmp/build.log 2>&1 || exit 20

# The pre-existing test suites must still run, including the API contract.
for suite in OpenApiTest RequestBodyTest TaskControllerTest BoardInvariantsTest TaskApiTestSupportTest; do
    test -s "target/surefire-reports/TEST-org.example.taskboard.$suite.xml" || exit 21
done
for report in target/surefire-reports/TEST-*.xml; do
    grep -q '<testsuite .*tests="[1-9]' "$report" || exit 21
    if grep -Eq '(failures|errors|skipped)="[1-9]' "$report"; then exit 21; fi
done
test -s target/task-board.jar || exit 21
