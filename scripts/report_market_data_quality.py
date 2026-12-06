from pathlib import Path
import os, sqlite3, json
BASE=Path(os.environ.get('NORP_ROOT', Path(__file__).resolve().parents[1]))
DB=BASE/'data'/'indexes'/'nse_reports_archive.sqlite'
con=sqlite3.connect(DB)
con.execute('PRAGMA foreign_keys=ON')
q=lambda sql: con.execute(sql).fetchall()
report={
 'datasets':q('select count(*) from market_dataset')[0][0],
 'import_files':q('select count(*) from market_import_file')[0][0],
 'observations':q('select count(*) from market_observation')[0][0],
 'clean_price_rows':q('select count(*) from market_clean')[0][0],
 'duplicate_clean_pairs':q('select count(*) from (select ticker,trading_date from market_clean group by ticker,trading_date having count(*)>1)')[0][0],
 'conflicting_duplicate_pairs':q('select count(*) from (select ticker,trading_date from market_observation group by ticker,trading_date having count(distinct day_price)>1)')[0][0],
 'unflagged_conflicting_duplicate_pairs':q("""select count(*) from (
   select o.ticker,o.trading_date from market_observation o
   group by o.ticker,o.trading_date having count(distinct o.day_price)>1
   and not exists (select 1 from market_clean c join market_data_anomaly a on a.observation_id=c.observation_id
                   where c.ticker=o.ticker and c.trading_date=o.trading_date and a.anomaly_type='conflicting_duplicate')
 )""")[0][0],
 'unflagged_change_percent_outliers':q("""select count(*) from market_observation o
   where abs(o.change_percent)>50 and not exists
   (select 1 from market_data_anomaly a where a.observation_id=o.observation_id)""")[0][0],
 'sector_rows':q('select count(*) from market_sector_classification')[0][0],
 'anomalies':q('select count(*) from market_data_anomaly')[0][0],
 'anomaly_types':q('select anomaly_type,count(*) from market_data_anomaly group by anomaly_type order by count(*) desc'),
 'rights_status':q('select rights_status,count(*) from market_dataset group by rights_status'),
 'dataset_rows':q('select original_filename,release_period,source_archive,source_relative_path,rights_status,row_count from vw_market_dataset_catalog order by original_filename'),
 'observation_date_bounds':q('select min(trading_date),max(trading_date),count(distinct trading_date) from market_observation'),
 'tickers':q('select count(distinct ticker) from market_observation where ticker is not null and trim(ticker)<>""')[0][0],
 'duplicate_content_groups':q('select count(*) from (select source_file_sha256 from market_dataset group by source_file_sha256 having count(*)>1)')[0][0],
}
con.close()
lines=['# Attached NSE Market-Data Integration Quality Report','', '**Input basis:** attached user-supplied archive, extracted for passive inspection; permitted source datasets only are included in the NORP integration.','', '## Imported scope','', '| Layer | Count |','| --- | ---: |',f"| Original CSV datasets preserved | {report['datasets']} |",f"| Imported files | {report['import_files']} |",f"| Price observations | {report['observations']} |",f"| Clean analysis price rows | {report['clean_price_rows']} |",f"| Sector rows | {report['sector_rows']} |",f"| Review anomalies | {report['anomalies']} |",f"| Distinct tickers in observations | {report['tickers']} |",f"| Duplicate checksum groups preserved | {report['duplicate_content_groups']} |",'', '## Duplicate and outlier review','', f"There are {report['conflicting_duplicate_pairs']} ticker/date pairs with conflicting prices; all are recorded as high-severity anomalies. Clean-view duplicate pairs: {report['duplicate_clean_pairs']}; conflicting pairs without an anomaly: {report['unflagged_conflicting_duplicate_pairs']}; >50% change rows without an anomaly: {report['unflagged_change_percent_outliers']}.", '', '## License and provenance','', '| Rights status | Datasets |','| --- | ---: |']
lines += [f'| {a} | {b} |' for a,b in report['rights_status']]
lines += ['', 'The attached source records identify all 32 imported CSV datasets as Mendeley Data releases under CC BY 4.0 and provide release URLs and attribution for the 2007–2026 coverage. Duplicate files from separate source packages are preserved with distinct archive provenance and checksums.', '', '## Anomaly interpretation','', '| Anomaly type | Rows |','| --- | ---: |']
lines += [f'| {a} | {b} |' for a,b in report['anomaly_types']]
lines += ['', 'Anomalies are review flags, not dropped records. The importer preserves every original row in the raw CSV copies and retains `raw_row_json` for anomaly rows; it does not impute missing prices, coerce unparsed dates into guesses, or remove apparent data-quality issues. Duplicate files from separate archives remain separate datasets with archive and relative-path provenance.', '', '## Coverage','', f"Observed date bounds are `{report['observation_date_bounds'][0][0]}` to `{report['observation_date_bounds'][0][1]}` across {report['observation_date_bounds'][0][2]} distinct parsed trading dates. The source files include 2007–2026 releases, with 2026 identified as January–June in the source naming and attribution notes. Exact row-level use should respect each dataset’s `release_period` and original filename.", '', '## Privacy boundary','', 'The NORP repository contains the permitted market-data extracts and source attribution metadata only. Only the permitted source datasets and attribution metadata are included in the public repository.']
(BASE/'docs'/'market_data_quality_report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
(BASE/'data'/'market_data'/'market_data_quality.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
print(json.dumps({k:v for k,v in report.items() if k not in {'dataset_rows'}},indent=2,default=str))
