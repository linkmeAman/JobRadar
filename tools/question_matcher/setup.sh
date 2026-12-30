#!/bin/bash
# Build and install the question matcher in data/question-matcher.
# Everything stays in that folder; delete it to remove the feature.
set -euo pipefail
cd "$(dirname "$0")/../.."
python=${PYTHON:-python3.14}
home=data/question-matcher
here=tools/question_matcher
mkdir -p "$home"

cleanup() {
  local status=$?
  set +e
  if [ "$status" -ne 0 ]; then
    if [ -e "$home/model.old" ]; then
      rm -rf "$home/model" && mv "$home/model.old" "$home/model"
    fi
    if [ -e "$home/venv.old" ]; then
      rm -rf "$home/venv" && mv "$home/venv.old" "$home/venv"
    fi
    rm -rf "$home/train" "$home/venv.new" "$home/model.new"
  else
    rm -rf "$home/train" "$home/venv.new" "$home/model.new" \
      "$home/model.old" "$home/venv.old"
  fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Restore if a previous run was killed mid-swap.
if [ ! -e "$home/model" ] && [ -e "$home/model.old" ]; then
  mv "$home/model.old" "$home/model"
fi
if [ ! -e "$home/venv" ] && [ -e "$home/venv.old" ]; then
  mv "$home/venv.old" "$home/venv"
fi
rm -rf "$home/venv.new" "$home/train" "$home/model.new" \
  "$home/model.old" "$home/venv.old"

echo "1/3 Software to run the model"
"$python" -m venv --clear "$home/venv.new"
"$home/venv.new/bin/python" -m pip install -q --no-cache-dir \
  --disable-pip-version-check --require-hashes -r "$here/requirements-run.txt"

echo "2/3 Software to train it (about 900 MB, removed afterwards)"
"$python" -m venv --clear "$home/train"
"$home/train/bin/python" -m pip install -q --no-cache-dir \
  --disable-pip-version-check --require-hashes -r "$here/requirements-train.txt"

echo "3/3 Training (low priority, no answers of yours are used)"
nice -n 15 "$home/train/bin/python" -B "$here/train.py" "$home/model.new" \
  --base "$home/base"
echo '["How soon can you join?"]' |
  "$home/venv.new/bin/python" -I -B "$here/predict.py" "$home/model.new"
echo

# Replace model and venv only after training and smoke check succeed.
if [ -e "$home/model" ]; then
  mv "$home/model" "$home/model.old"
fi
mv "$home/model.new" "$home/model"
if [ -e "$home/venv" ]; then
  mv "$home/venv" "$home/venv.old"
fi
mv "$home/venv.new" "$home/venv"
echo "Ready. Restart the dashboard to use it."
