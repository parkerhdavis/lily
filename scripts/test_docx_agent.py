# SPDX-License-Identifier: AGPL-3.0-or-later

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import docx_edit
import lily_cli
from test_docx_edit import make_docx, paragraph


class DocxAgentTests(unittest.TestCase):
	def test_agent_candidate_is_reproduced_and_review_is_bound_to_its_hash(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			base = directory / "base.docx"
			make_docx(base, paragraph("JOHN DOE", "00000060"))
			client = directory / "client"
			client.mkdir()
			client_lily = client / "Client.lily"
			client_lily.write_text('{"lily_type":"client","variables":{}}')
			output = directory / "output"
			agent = directory / "fake-agent"
			agent.write_text(
				"""#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path
repo = Path(os.environ['LILY_AGENT_REPO'])
sys.path.insert(0, str(repo / 'scripts'))
import docx_edit
out = Path(os.environ['LILY_AGENT_OUT'])
base = Path(os.environ['LILY_AGENT_BASE'])
out.mkdir(parents=True, exist_ok=True)
edits = out / 'edits.json'
edits.write_text(json.dumps({'lily_type':'docx-edit-script','version':1,'edits':[{'op':'replace_text','find':'JOHN DOE','replace':'JESSIE FLANAGAN','expected':1}]}))
candidate = out / 'candidate.docx'
report = docx_edit.apply_edits(base, candidate, edits)
(out / 'edit-report.json').write_text(json.dumps(report))
(out / 'flags.json').write_text('[]')
(out / 'summary.md').write_text('Replaced the client name and reviewed page 1.')
(out / 'review.json').write_text(json.dumps({'lily_type':'docx-agent-review','version':1,'candidate_sha256':report['candidate_sha256'],'content_reviewed':True,'formatting_reviewed':True,'reviewed_pages':['page-1.png']}))
"""
			)
			agent.chmod(0o755)
			args = argparse.Namespace(
				base=str(base),
				client_dir=str(client),
				output_dir=str(output),
				guidance=[],
				agent_backend="opencode",
				agent_command=str(agent),
				agent_model=None,
				timeout=30,
				dpi=80,
			)
			with patch.object(
				lily_cli,
				"render_pdf_pages",
				return_value={"pages": 1, "pdf": "candidate.pdf", "images": ["page-1.png"]},
			):
				stdout = io.StringIO()
				with contextlib.redirect_stdout(stdout):
					lily_cli.command_docx_draft_agent(args)
			result = json.loads(stdout.getvalue())
			self.assertTrue(result["approvable"])
			self.assertTrue(Path(result["candidate"]).is_file())
			self.assertEqual(result["candidate_sha256"], docx_edit.sha256(Path(result["candidate"]).read_bytes()))
			with base.open("rb") as original:
				self.assertNotEqual(original.read(), Path(result["candidate"]).read_bytes())
			self.assertEqual('{"lily_type":"client","variables":{}}', client_lily.read_text())


if __name__ == "__main__":
	unittest.main()
