"""Constants more than one stage of the OSM cleanup workflow uses."""

from __future__ import annotations

import xml.etree.ElementTree as ET

_WORKFLOW_UNSET = object()

_NETWORK_LAYER_ERRORS = (OSError, ET.ParseError, ValueError)
