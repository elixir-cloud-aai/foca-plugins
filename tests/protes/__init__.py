"""Copies of proTES' events of finished tasks and stages, for contract tests.

`event.py` is an unchanged copy of `pro_tes/events/event.py`, and `stage.py`
one of `pro_tes/stages/event.py`, but for the import of the former, of proTES
(https://github.com/elixir-cloud-aai/proTES, Apache License 2.0) at commit
`840f8b27d85ea3a16f6974f2e96e8c3dc8fd94e8`. They need only FOCA. They are
copies, so that CI depends neither on proTES' moving branch nor on its
dependencies; replace them, and the commit above, when proTES changes them.
"""
