"""MES-style production support on top of incident management.

* ``problems``   - link repeated incidents to one Problem, known-error database
* ``rca``        - 5 Whys + fishbone (6M) RCA: agent-drafted, human-approved
* ``oncall``     - 24x7 shift rotation (primary / secondary)
* ``escalation`` - severity-based escalation policy and evaluation
* ``bridge``     - factory escalation bridge for production-down events
* ``kpis``       - MTTA, MTTR, downtime by line/tool, repeat-incident rate
* ``seed``       - deterministic simulated fab data (labelled simulated)
"""
