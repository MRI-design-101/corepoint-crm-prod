#!/usr/bin/env bash
HOST_REF=$(hostname 2>/dev/null || echo "IU-WORKSTATION")
echo "<span foreground=\"#00f0ff\" weight=\"bold\">${HOST_REF}</span>"
