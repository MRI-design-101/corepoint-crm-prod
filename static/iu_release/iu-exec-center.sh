#!/usr/bin/env bash
HOST_RAW=$(hostname 2>/dev/null || echo "IU-WORKSTATION")
REF=$(echo "$HOST_RAW" | sed -E 's/^.*[Dd]esk-//; s/^.*[Ll]ap-//')
echo "<span foreground=\"#ff1a4a\" weight=\"bold\">IU</span><span foreground=\"#64748b\" weight=\"bold\">-</span><span foreground=\"#00f0ff\" weight=\"bold\">${REF}</span>"
