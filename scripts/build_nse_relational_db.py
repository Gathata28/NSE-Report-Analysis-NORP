from __future__ import annotations
# Portable project root: set NORP_ROOT to override when invoked outside the repository.
from pathlib import Path as _Path
import os as _os
PROJECT_ROOT = _Path(_os.environ.get('NORP_ROOT', _Path(__file__).resolve().parents[1]))

import csv, hashlib, json, os, re, sqlite3, subprocess, shutil
from datetime import datetime, timezone
from pathlib import Path

from norp_db import connect, integrity_errors

BASE = Path(__import__('os').environ.get('NORP_ROOT', Path(__file__).resolve().parents[1]))
ROOT = BASE / 'data' / 'indexes' if (BASE / 'data' / 'indexes' / 'nse_reports_normalized_validated.csv').exists() else BASE
PDF_ROOT = BASE / 'data' / 'retrieved' if (BASE / 'data' / 'retrieved').exists() else BASE
DB = ROOT / 'nse_reports_archive.sqlite'
SCHEMA = (BASE / 'schema' / 'nse_archive_schema.sql') if (BASE / 'schema' / 'nse_archive_schema.sql').exists() else ROOT / 'nse_archive_schema.sql'

def rows(path):
    with path.open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))

def val(row, *names):
    for n in names:
        x = row.get(n)
        if x not in (None, ''):
            return x.strip() if isinstance(x, str) else x
    return None

def nullable(x):
    return None if x in (None, '') else x

def norm_date(x):
    if not x:
        return None
    x = str(x).strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(x, fmt).date().isoformat()
        except ValueError:
            pass
    return x

def bool01(x):
    return 1 if str(x).lower() in ('1','yes','true','y') else 0

def source_tier(x):
    s = (x or '').lower()
    if 'secondary' in s or 'wikipedia' in s:
        return 'secondary_discovery_only'
    if 'cma' in s or 'regulator' in s:
        return 'cma_fallback'
    if 'nse' in s or 'exchange' in s:
        return 'nse_fallback'
    if 'api' in s or 'cdn' in s:
        return 'issuer_controlled_api_or_cdn'
    if 'issuer' in s or 'first' in s or 'official' in s:
        return 'issuer_first_party'
    return 'unknown'


def infer_report_period(row, fiscal_year_end=None):
    """Infer a period end only when a year and a recognizable frequency exist."""
    text = ' '.join(str(val(row, name) or '') for name in ('document_title', 'webpage_title', 'download_url', 'report_year_label'))
    year_match = re.search(r'(?<!\d)(19\d{2}|20\d{2})(?!\d)', text)
    if not year_match:
        return None, None, None
    year = int(year_match.group(1))
    frequency = (val(row, 'report_frequency') or '').lower()
    upper = text.upper()
    month, day = 12, 31
    if any(token in upper for token in ('H1', 'H1 ', 'HALF YEAR', 'HALF-YEAR', 'INTERIM')) or 'semi' in frequency:
        month, day = 6, 30
    elif re.search(r'\bQ1\b|FIRST QUARTER|3 MONTH', upper):
        month, day = 3, 31
    elif re.search(r'\bQ2\b|SECOND QUARTER|6 MONTH', upper):
        month, day = 6, 30
    elif re.search(r'\bQ3\b|THIRD QUARTER|9 MONTH', upper):
        month, day = 9, 30
    elif re.search(r'\bQ4\b|FOURTH QUARTER', upper):
        month, day = 12, 31
    elif 'quarter' not in frequency and 'annual' not in frequency and 'full-year' not in frequency and 'periodic' not in frequency:
        return None, None, None
    if fiscal_year_end and re.fullmatch(r'\d{2}-\d{2}', str(fiscal_year_end)):
        month, day = map(int, str(fiscal_year_end).split('-'))
    return str(year), f'{year:04d}-{month:02d}-{day:02d}', 'inferred_from_title'

def extract_pdf_pages(pdf_path):
    binary = shutil.which('pdftotext')
    if binary is None:
        raise RuntimeError('pdftotext is required to rebuild the database. Install poppler-utils and retry.')
    out = pdf_path.with_suffix('.txt')
    subprocess.run([binary,'-layout',str(pdf_path),str(out)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    text = out.read_text(errors='replace') if out.exists() else ''
    pages = [p.strip() for p in text.split('\f')]
    if any(len(p) >= 40 for p in pages):
        return [(i+1, p, 'pdftotext-layout') for i,p in enumerate(pages) if p]
    ocr = pdf_path.with_suffix('.ocr.txt')
    if ocr.exists():
        opages = [p.strip() for p in ocr.read_text(errors='replace').split('\f')]
        return [(i+1, p, 'tesseract-ocr') for i,p in enumerate(opages) if p]
    return [(i+1, p, 'pdftotext-layout') for i,p in enumerate(pages) if p]

def probable_facts(page_text):
    facts=[]
    for line in page_text.splitlines():
        line=' '.join(line.split())
        if not line or len(line)>240:
            continue
        m=re.match(r'^([A-Za-z][A-Za-z0-9 ,.&()/%\-]{2,100}?)\s+((?:\(?[0-9][0-9,\.]*\)?)(?:\s+[0-9][0-9,\.]*\)?){0,3})$',line)
        if m:
            nums=re.findall(r'\(?[0-9][0-9,\.]*\)?',m.group(2))
            facts.append((m.group(1).strip(), line, nums))
    return facts


def preserve_market_data(con, source_db):
    """Copy the separately imported market layer into a rebuilt database."""
    if not source_db or not Path(source_db).exists():
        return 0
    con.execute('ATTACH DATABASE ? AS old_market', (str(source_db),))
    try:
        old_tables = {row[0] for row in con.execute("SELECT name FROM old_market.sqlite_master WHERE type='table'")}
        required = {'market_dataset', 'market_observation', 'market_sector_classification', 'market_import_file', 'market_data_anomaly'}
        if not required.issubset(old_tables):
            return 0
        for table, columns in (
            ('market_dataset', 'dataset_id,dataset_name,original_filename,source_archive,source_relative_path,release_period,source_url,source_title,source_provider,license_name,license_url,attribution,rights_status,source_file_sha256,source_file_bytes,imported_at,notes'),
            ('market_observation', 'observation_id,dataset_id,source_row_number,trading_date,ticker,company_name,low_12m,high_12m,day_low,day_high,day_price,previous_price,change_value,change_percent,volume,adjusted_price,adjustment_factor,raw_row_json,parse_status,anomaly_status,notes'),
            ('market_sector_classification', 'sector_id,dataset_id,source_row_number,sector,ticker,company_name,raw_row_json,parse_status'),
            ('market_import_file', 'import_file_id,dataset_id,original_archive,extracted_relative_path,file_sha256,byte_size,row_count,file_format,rights_status,notes'),
            ('market_data_anomaly', 'anomaly_id,dataset_id,observation_id,source_row_number,anomaly_type,severity,detail,detected_at,resolution_status'),
        ):
            con.execute(f'INSERT INTO {table} ({columns}) SELECT {columns} FROM old_market.{table}')
        con.execute("DELETE FROM market_data_anomaly WHERE anomaly_type='conflicting_duplicate'")
        con.execute('''
            INSERT INTO market_data_anomaly(dataset_id, observation_id, source_row_number,
                anomaly_type, severity, detail, detected_at, resolution_status)
            SELECT MIN(o.dataset_id), MIN(o.observation_id), MIN(o.source_row_number),
                'conflicting_duplicate', 'high',
                'Multiple release rows for the same ticker/date have different day_price values.',
                ?, 'open'
            FROM market_observation o
            WHERE o.trading_date IS NOT NULL AND o.ticker IS NOT NULL
            GROUP BY o.ticker, o.trading_date
            HAVING COUNT(DISTINCT o.day_price) > 1
        ''', (datetime.now(timezone.utc).isoformat(),))
        con.execute('''
            INSERT INTO market_data_anomaly(dataset_id, observation_id, source_row_number,
                anomaly_type, severity, detail, detected_at, resolution_status)
            SELECT o.dataset_id, o.observation_id, o.source_row_number,
                'extreme_change_percent', 'review',
                'Absolute change_percent exceeds 50 and requires review.', ?, 'open'
            FROM market_observation o
            WHERE ABS(o.change_percent) > 50
              AND NOT EXISTS (
                SELECT 1 FROM market_data_anomaly a
                WHERE a.observation_id=o.observation_id AND a.anomaly_type='extreme_change_percent'
              )
        ''', (datetime.now(timezone.utc).isoformat(),))
        con.execute('''
            INSERT INTO market_clean(ticker, trading_date, observation_id, dataset_id, selection_reason)
            SELECT o.ticker, o.trading_date, o.observation_id, o.dataset_id,
                'latest_release_non_null_volume_lowest_observation_id'
            FROM market_observation o JOIN market_dataset d ON d.dataset_id=o.dataset_id
            WHERE o.trading_date IS NOT NULL AND o.ticker IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM market_observation newer JOIN market_dataset newer_d ON newer_d.dataset_id=newer.dataset_id
                WHERE newer.ticker=o.ticker AND newer.trading_date=o.trading_date AND (
                  CASE newer_d.release_period WHEN '2026' THEN 7 WHEN '2025' THEN 6 WHEN '2023-2024' THEN 5 WHEN '2022' THEN 4 WHEN '2021' THEN 3 WHEN '2013-2020' THEN 2 WHEN '2007-2012' THEN 1 ELSE 0 END
                  > CASE d.release_period WHEN '2026' THEN 7 WHEN '2025' THEN 6 WHEN '2023-2024' THEN 5 WHEN '2022' THEN 4 WHEN '2021' THEN 3 WHEN '2013-2020' THEN 2 WHEN '2007-2012' THEN 1 ELSE 0 END
                  OR (newer_d.release_period=d.release_period AND newer.volume IS NOT NULL AND o.volume IS NULL)
                  OR (newer_d.release_period=d.release_period AND ((newer.volume IS NOT NULL) = (o.volume IS NOT NULL)) AND newer.observation_id < o.observation_id)
                )
              )
        ''')
        return con.execute('SELECT COUNT(*) FROM market_observation').fetchone()[0]
    finally:
        con.commit()
        con.execute('DETACH DATABASE old_market')

def main():
    master=rows(ROOT/'nse_reports_normalized_validated.csv')
    current=rows(ROOT/'current_nse_universe.csv')
    hist=rows(ROOT/'historical_nse_universe.csv')
    gaps=rows(ROOT/'current_gap_disclosures.csv')
    validation=rows(ROOT/'nse_link_validation_sample.csv')
    manifest=rows(ROOT/'downloaded_files_manifest.csv')
    existing_market_db = DB if DB.exists() else None
    if existing_market_db:
        with sqlite3.connect(existing_market_db) as probe:
            has_market_rows = probe.execute('SELECT COUNT(*) FROM sqlite_master WHERE name="market_observation"').fetchone()[0] > 0 and probe.execute('SELECT COUNT(*) FROM market_observation').fetchone()[0] > 0
        if not has_market_rows:
            backup = DB.with_name(DB.name + '.bak')
            if backup.exists():
                with sqlite3.connect(backup) as backup_probe:
                    backup_has_rows = backup_probe.execute('SELECT COUNT(*) FROM sqlite_master WHERE name="market_observation"').fetchone()[0] > 0 and backup_probe.execute('SELECT COUNT(*) FROM market_observation').fetchone()[0] > 0
                if backup_has_rows:
                    existing_market_db = backup
    build_db = DB.with_name(DB.name + '.new')
    if build_db.exists(): build_db.unlink()
    con=connect(build_db)
    con.executescript(SCHEMA.read_text())
    cur=con.cursor()
    now=datetime.now(timezone.utc).isoformat()
    cur.execute('INSERT INTO extraction_run(run_started_at,pipeline_version,input_record_count,notes) VALUES (?,?,?,?)',(now,'nse-relational-v1',len(master),'Metadata imported from normalized archive; local PDF text/fact extraction is conservative and review-flagged.'))
    run_id=cur.lastrowid
    preserved_market_rows = preserve_market_data(con, existing_market_db)

    issuer_keys={}
    issuer_rows=list(current)+list(hist)
    for r in issuer_rows:
        ticker=val(r,'ticker','Ticker')
        name=val(r,'legal_or_display_name','issuer','Issuer') or 'Unknown issuer'
        key=(ticker or '', name.lower())
        if key in issuer_keys: continue
        cur.execute('INSERT INTO issuer(canonical_name,canonical_ticker,sector,isin,fiscal_year_end,listing_status,status_as_of,coverage_state,notes) VALUES (?,?,?,?,?,?,?,?,?)',(
            name,ticker,nullable(val(r,'sector')),nullable(val(r,'isin')),nullable(val(r,'fiscal_year_end')),nullable(val(r,'status_as_of_2026-08-27','listing_status')), '2026-08-27', 'historical_candidate' if 'historical' in (val(r,'status_as_of_2026-08-27') or '').lower() or 'absent' in (val(r,'status_as_of_2026-08-27') or '').lower() else 'current_or_candidate', nullable(val(r,'notes'))))
        issuer_keys[key]=cur.lastrowid
    for r in master:
        ticker=val(r,'ticker'); name=val(r,'issuer') or 'Unknown issuer'; key=(ticker or '',name.lower())
        if key not in issuer_keys:
            cur.execute('INSERT INTO issuer(canonical_name,canonical_ticker,coverage_state) VALUES (?,?,?)',(name,ticker,'report_only'))
            issuer_keys[key]=cur.lastrowid
    for r in hist:
        ticker=val(r,'ticker'); name=val(r,'legal_or_display_name') or 'Unknown issuer'; iid=issuer_keys.get((ticker or '',name.lower()))
        if iid and val(r,'notes') and 'predecessor' in val(r,'notes').lower():
            cur.execute('INSERT OR IGNORE INTO issuer_alias(issuer_id,alias_name,alias_ticker,alias_type,source_url,confidence,notes) VALUES (?,?,?,?,?,?,?)',(iid,'Kenya Orchards Limited','ORCH','predecessor_name',val(r,'status_source_url'),'medium',val(r,'notes')))
    for r in master:
        rid=val(r,'record_id'); ticker=val(r,'ticker'); name=val(r,'issuer') or 'Unknown issuer'; iid=issuer_keys[(ticker or '',name.lower())]
        source_period = norm_date(val(r,'report_period_end'))
        inferred_year, inferred_period, inferred_source = infer_report_period(r, None)
        period_end = source_period or inferred_period
        date_source = 'source' if source_period else (inferred_source or 'missing')
        year_label = nullable(val(r,'report_year_label')) or inferred_year
        cur.execute('INSERT INTO report(report_id,issuer_id,ticker,report_frequency,document_subtype,core_report_flag,report_year_label,report_period_start,report_period_end,date_source,publication_date,document_title,webpage_title,collection_date,dedupe_group,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(
            rid,iid,ticker,nullable(val(r,'report_frequency')),nullable(val(r,'document_subtype')),bool01(val(r,'core_report_flag')),year_label,None,period_end,date_source,norm_date(val(r,'publication_date')),nullable(val(r,'document_title')),nullable(val(r,'webpage_title')),nullable(val(r,'collection_date')),nullable(val(r,'dedupe_group')),nullable(val(r,'notes'))))
        st=source_tier(val(r,'source_tier'))
        cur.execute('INSERT INTO report_source(report_id,source_page_url,download_url,source_tier,source_title,content_type,http_status,final_url,publication_date,is_preferred) VALUES (?,?,?,?,?,?,?,?,?,1)',(rid,nullable(val(r,'source_page_url')),nullable(val(r,'download_url')),st,nullable(val(r,'document_title') or val(r,'webpage_title')),nullable(val(r,'content_type')),int(val(r,'http_status')) if str(val(r,'http_status') or '').isdigit() else None,nullable(val(r,'final_url')),norm_date(val(r,'publication_date'))))
        sid=cur.lastrowid
        status=val(r,'link_verification_status') or ('sample_validated' if val(r,'http_status') in ('200','206') else 'issuer_link_pending')
        cur.execute('INSERT INTO report_validation(report_id,source_id,validation_date,validation_method,observed_content_type,http_status,verification_status,error_text,evidence_text) VALUES (?,?,?,?,?,?,?,?,?)',(rid,sid,norm_date(val(r,'validation_date')),nullable(val(r,'validation_method')),nullable(val(r,'content_type_observed') or val(r,'content_type')),int(val(r,'http_status')) if str(val(r,'http_status') or '').isdigit() else None,status,nullable(val(r,'validation_error')),None))
    def resolve_issuer(ticker, name):
        key=(ticker or '', (name or '').lower())
        if key in issuer_keys: return issuer_keys[key]
        matches=[iid for (t,n),iid in issuer_keys.items() if ticker and t==ticker]
        return matches[0] if matches else None
    for r in gaps:
        ticker=val(r,'ticker'); name=val(r,'issuer') or 'Unknown issuer'; iid=resolve_issuer(ticker,name)
        if iid:
            cur.execute('INSERT INTO coverage_gap(issuer_id,ticker,gap_scope,gap_description,reference_date,source_url,treatment,status) VALUES (?,?,?,?,?,?,?,?)',(iid,ticker,'current_universe',val(r,'status_at_reference_date') or '', '2026-08-27',val(r,'official_route'),val(r,'treatment') or '', 'open'))
    for r in manifest:
        rid=val(r,'record_id','report_id')
        path=val(r,'local_path','path','file_path')
        if not rid or not path: continue
        p=PDF_ROOT/path if not str(path).startswith('/') else Path(path)
        if not p.exists(): continue
        sha=hashlib.sha256(p.read_bytes()).hexdigest()
        cur.execute('SELECT source_id FROM report_source WHERE report_id=? ORDER BY source_id LIMIT 1',(rid,)); s=cur.fetchone()
        cur.execute('INSERT OR IGNORE INTO report_file(report_id,source_id,local_path,byte_size,sha256,retrieved_at,checksum_status) VALUES (?,?,?,?,?,?,?)',(rid,s[0] if s else None,str(p.relative_to(BASE) if p.is_relative_to(BASE) else p),p.stat().st_size,sha,now,'verified'))
        cur.execute('SELECT file_id FROM report_file WHERE report_id=? AND local_path=?',(rid,str(p.relative_to(BASE) if p.is_relative_to(BASE) else p))); file_id=cur.fetchone()[0]
        for page_no,text,method in extract_pdf_pages(p):
            cur.execute('INSERT INTO report_text(report_id,file_id,page_number,section_name,extraction_method,text_content,extraction_status) VALUES (?,?,?,?,?,?,?)',(rid,file_id,page_no,None,method,text,'extracted'))
            cur.execute('INSERT INTO report_qualitative(report_id,file_id,topic,statement_text,source_page,source_locator,quality_status,confidence) VALUES (?,?,?,?,?,?,?,?)',(rid,file_id,'unclassified_ocr_text',text,page_no,'complete OCR page text','needs_review','unresolved'))
            for metric,line,nums in probable_facts(text):
                cur.execute('INSERT INTO report_fact(report_id,file_id,metric_name,fact_type,value_numeric,value_text,unit,currency,period_start,period_end,comparative_period_end,source_page,source_locator,definition_text,quality_status,confidence,notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,file_id,metric,'candidate_numeric',None,line,None,None,None,None,None,page_no,'line-level heuristic',None,'needs_review','unresolved','Automatically surfaced from local PDF text; numeric parsing intentionally withheld until manual/table validation.'))
    for r in validation:
        rid=val(r,'record_id','report_id')
        if rid:
            cur.execute('UPDATE report_validation SET validation_date=COALESCE(validation_date,?),validation_method=COALESCE(validation_method,?),observed_content_type=COALESCE(observed_content_type,?),http_status=COALESCE(http_status,?),verification_status=?,error_text=COALESCE(error_text,?) WHERE report_id=?',(norm_date(val(r,'validation_date')),val(r,'validation_method'),val(r,'content_type_observed','content_type'),int(val(r,'http_status')) if str(val(r,'http_status') or '').isdigit() else None,val(r,'verification_status') or val(r,'status') or 'sample_validated',val(r,'error','validation_error'),rid))
    artifacts=['nse_reports_normalized_validated.csv','nse_first_party_tranche_index.csv','current_nse_universe.csv','current_issuer_coverage_log.csv','historical_nse_universe.csv','current_gap_disclosures.csv','nse_link_validation_sample.csv','downloaded_files_manifest.csv']
    for name in artifacts:
        p=ROOT/name
        if p.exists(): cur.execute('INSERT INTO source_artifact(artifact_name,artifact_type,local_path,sha256,description) VALUES (?,?,?,?,?)',(name,'csv',str(p.relative_to(BASE) if p.is_relative_to(BASE) else p),hashlib.sha256(p.read_bytes()).hexdigest(), 'Imported or supporting archive artifact'))
    cur.execute('UPDATE extraction_run SET run_completed_at=?,report_count=?,issuer_count=?,fact_count=(SELECT COUNT(*) FROM report_fact),qualitative_count=(SELECT COUNT(*) FROM report_qualitative),warning_count=(SELECT COUNT(*) FROM report_fact WHERE quality_status<>"validated"),error_count=0 WHERE run_id=?',(datetime.now(timezone.utc).isoformat(),len(master),len(issuer_keys),run_id))
    con.commit()
    summary = {
        'database': str(DB),
        'reports': len(master),
        'issuers': len(issuer_keys),
        'facts': cur.execute('SELECT COUNT(*) FROM report_fact').fetchone()[0],
        'text_rows': cur.execute('SELECT COUNT(*) FROM report_text').fetchone()[0],
        'files': cur.execute('SELECT COUNT(*) FROM report_file').fetchone()[0],
        'gaps': cur.execute('SELECT COUNT(*) FROM coverage_gap').fetchone()[0],
        'preserved_market_rows': preserved_market_rows,
    }
    violations = integrity_errors(con)
    if violations:
        raise RuntimeError(f'new database has foreign-key violations: {violations[:3]}')
    con.close()
    if DB.exists():
        os.replace(DB, DB.with_name(DB.name + '.bak'))
    os.replace(build_db, DB)
    print(json.dumps(summary, indent=2))
if __name__=='__main__': main()
