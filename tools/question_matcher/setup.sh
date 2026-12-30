#!/bin/bash
# Build and install the question matcher in data/question-matcher.
# Everything stays in that folder; delete it to remove the feature.
set -euo pipefail
cd "$(dirname "$0")/../.."
python=${PYTHON:-python3.14}
home=data/question-matcher
here=tools/question_matcher
mkdir -p "$home"

echo "1/3 Software to run the model"
"$python" -m venv --clear "$home/venv"
"$home/venv/bin/python" -m pip install -q --disable-pip-version-check \
  --require-hashes -r "$here/requirements-run.txt"

echo "2/3 Software to train it (about 900 MB, removed afterwards)"
trap 'rm -rf "$home/train" "$home/model.new"' EXIT
"$python" -m venv --clear "$home/train"
"$home/train/bin/python" -m pip install -q --disable-pip-version-check \
  --require-hashes -r "$here/requirements-train.txt"

echo "3/3 Training (low priority, no answers of yours are used)"
rm -rf "$home/model.new"
nice -n 15 "$home/train/bin/python" "$here/train.py" "$home/model.new" \
  --base "$home/base"
echo '["How soon can you join?"]' |
  "$home/venv/bin/python" -I "$here/predict.py" "$home/model.new"
echo
rm -rf "$home/model"
mv "$home/model.new" "$home/model"
echo "Ready. Restart the dashboard to use it."
