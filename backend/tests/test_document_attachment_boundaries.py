"""Keep the user's separate attachments through editing and actual DOCX export."""
from io import BytesIO
from unittest.mock import AsyncMock
import pytest
from docx import Document
from complete_form_cases import make_state
from app.services.document_form_rules import PROFILE_BY_FORM
from app.services.document_form_composition import prepare_form_document,form_presentation_fields
from app.services.document_docx_template import fill_docx_template
from app.services.document_export_contract import EDITOR_VERSION
from app.services.document_scenarios import SCENARIOS

ITEMS=['Копия договора займа № 7',
       'Распечатанная выписка банковского перевода от 1 сентября 2026 года',
       'Расчёт неустойки за указанный период']


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario',[k for k in PROFILE_BY_FORM if any(f.key=='attachments' for f in SCENARIOS[k].fields)])
async def test_source_line_breaks_remain_three_numbered_docx_attachments(scenario):
    state=make_state(scenario)
    source=ITEMS[0]+'\n'+ITEMS[1]+' \n'+ITEMS[2]
    state['fields']['attachments']={'status':'filled','value':source,'original':source,'evidence':source}
    state,_=await prepare_form_document(state,None)
    fields=form_presentation_fields(state)
    expected=[f'{i}. {text}.' for i,text in enumerate(ITEMS,1)]
    assert fields['attachments']['value'].splitlines()==expected
    payload=fill_docx_template(state['text_package'],SCENARIOS[scenario],fields)
    doc=Document(BytesIO(payload))
    lines=[line for paragraph in doc.paragraphs for line in paragraph.text.splitlines()]
    for table in doc.tables:
        lines.extend(line for row in table.rows for cell in row.cells for line in cell.text.splitlines())
    # Contract templates may prefix the first item with a clause number.
    # Each supplied attachment must still occupy its own numbered line.
    assert all(any(line.endswith(item) for line in lines) for item in expected),(scenario,lines)
    assert state['fields']['attachments']['value']==source


@pytest.mark.asyncio
async def test_cached_old_export_is_regenerated_with_separate_attachments(client,db_session,tmp_path,monkeypatch):
    from app.models.chat import ChatSession
    monkeypatch.setattr('app.core.config.settings.DOCUMENTS_STORAGE_DIR',str(tmp_path))
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client',AsyncMock(side_effect=RuntimeError('offline')))
    state=make_state('pretense_debt_loan')
    source='\n'.join(ITEMS)
    state['fields']['attachments']={'status':'filled','value':source,'original':source,'evidence':source}
    state.update(draft_version=17,draft_fields={'attachments':'1. '+' '.join(ITEMS)+'.'})
    chat=ChatSession(user_id=1,title='attachments',document_workflow=state)
    db_session.add(chat);await db_session.commit()
    result=await client.post(f'/documents/interviews/{chat.id}/export')
    assert result.status_code==201,result.text
    download=await client.get('/documents/'+result.json()['document_id']+'/download')
    assert download.status_code==200
    text='\n'.join(p.text for p in Document(BytesIO(download.content)).paragraphs)
    for i,item in enumerate(ITEMS,1):assert f'{i}. {item}.' in text
    assert chat.document_workflow['draft_version']==EDITOR_VERSION
    assert chat.document_workflow['draft_version']>17
