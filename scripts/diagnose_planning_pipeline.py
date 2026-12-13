"""Trace the existing typed pipeline against independent, executable SQL oracles."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.reasoning.analytical_ir import (AnalyticalPlan, Expression as E, Node,
    NamedExpression as N, SourceReference, Requirement, OutputContract, OutputField, Order, col, literal)
from agent.reasoning.clause_coverage import decompose_question
from agent.reasoning.requirements import RequirementExtractor, source_catalog
from agent.reasoning.planning_wire import compact_plan
from agent.verification.plan_verifier import verify_plan
from agent.compilation.sql_compiler import SQLCompiler
from agent.verification.compiled_query_verifier import verify_sql_artifact
from agent.verification.result_verifier import verify_result
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor


def fixtures(directory, variant):
    names = [('Samples', 'Labels', 'id', 'band', 'value', 'stamp', 'label_id', 'title'),
             ('Measurements', 'Stations', 'key', 'zone', 'reading', 'observed', 'station_key', 'caption'),
             ('Fact Events', 'Lookup Units', 'Event Key', 'Area Code', 'Net Amount', 'Event Date', 'Unit Key', 'Unit Name')][variant]
    table, lookup, key, group, value, stamp, fk, label = names
    q = lambda name: '"' + name.replace('"', '""') + '"'
    path = directory / f'matrix-{variant}-{uuid4().hex[:8]}.db'
    with sqlite3.connect(path) as db:
        db.execute(f'CREATE TABLE {q(lookup)} ({q(key)} INTEGER PRIMARY KEY, {q(label)} TEXT)')
        db.execute(f'CREATE TABLE {q(table)} ({q(key)} INTEGER PRIMARY KEY, {q(group)} TEXT, {q(value)} REAL, {q(stamp)} DATE, {q(fk)} INTEGER REFERENCES {q(lookup)}({q(key)}))')
        db.executemany(f'INSERT INTO {q(lookup)} VALUES (?,?)', [(1,'A'),(2,'B'),(3,'C')])
        db.executemany(f'INSERT INTO {q(table)} VALUES (?,?,?,?,?)', [(1,'x',4,'2025-01-01',1),(2,'x',6,'2025-01-03',1),(3,'y',3,'2025-02-01',2),(4,'z',12,'2025-02-02',3)])
    connector = SQLAlchemyConnector('', 0, '', '', str(path.resolve()), dialect='sqlite', connection_id='diagnostic')
    schema = {'sql': {'databases': {'diagnostic': connector.get_schema_metadata()}}, 'excel': {}}
    return names, connector, schema


def cases(names):
    table, lookup, key, group, value, stamp, fk, label = names
    q = lambda name: '"' + name.replace('"', '""') + '"'
    def source(identifier='n1', name=table):
        return Node(id=identifier, kind='source', source=SourceReference(kind='sql', source_id='diagnostic', table=name))
    def binary(op, a, b): return E(kind='binary', op=op, args=[a,b])
    def aggregate(op, ref='n1', name=value): return E(kind='aggregate', op=op, args=[col(ref,name)])
    def project(ref, fields): return [N(name=name, expression=col(ref,name)) for name in fields]
    def emit(operation, question, nodes, fields, oracle, kind='output'):
        clauses = decompose_question(question)
        for node in nodes:
            if node.kind != 'source': node.requirements = ['req_1']
        plan = AnalyticalPlan(version='2.1', question_clauses=clauses,
            requirements=[Requirement(id='req_1',kind=kind,text=question,evidence=question,
                source_clause_ids=[c.id for c in clauses],outputs=[name for name,_ in fields])],
            nodes=nodes, output=nodes[-1].id,
            contract=OutputContract(fields=[OutputField(name=name,dtype=dtype,requirements=['req_1']) for name,dtype in fields]))
        return operation, question, plan, oracle
    fields = [(key,'integer'),(value,'number')]
    yield emit('retrieval',f'Show {key} and {value} from {table}',[source(),Node(id='n2',kind='project',inputs=['n1'],expressions=project('n1',[key,value]))],fields,f'SELECT {q(key)},{q(value)} FROM {q(table)}')
    for operation, predicate, wording, clause in [
        ('filter',binary('eq',col('n1',group),literal('x')),f"{group} equals 'x'",f"{q(group)}='x'"),
        ('numeric',binary('gt',col('n1',value),literal(5)),f'{value} > 5',f'{q(value)}>5'),
        ('date_filter',binary('ge',col('n1',stamp),E(kind='literal',value='2025-02-01',literal_type='date')),f'{stamp} since 2025-02-01',f"{q(stamp)}>='2025-02-01'")]:
        yield emit(operation,f'Show {key} and {value} from {table} where {wording}',[source(),Node(id='n2',kind='filter',inputs=['n1'],predicate=predicate),Node(id='n3',kind='project',inputs=['n2'],expressions=project('n2',[key,value]))],fields,f'SELECT {q(key)},{q(value)} FROM {q(table)} WHERE {clause}',kind='time' if operation=='date_filter' else 'filter')
    yield emit('aggregation',f'Calculate sum of {value} from {table}',[source(),Node(id='n2',kind='aggregate',inputs=['n1'],expressions=[N(name='total',expression=aggregate('sum'))])],[('total','number')],f'SELECT SUM({q(value)}) total FROM {q(table)}','metric')
    grouped = Node(id='n2',kind='aggregate',inputs=['n1'],group_by=[group],grain=[group],expressions=[N(name=group,expression=col('n1',group)),N(name='total',expression=aggregate('sum'))])
    yield emit('grouping',f'Sum {value} by {group} from {table}',[source(),grouped.model_copy(deep=True)],[(group,'string'),('total','number')],f'SELECT {q(group)},SUM({q(value)}) total FROM {q(table)} GROUP BY {q(group)}','metric')
    for operation, field, kind in [('sort',value,'ranking'),('date_sort',stamp,'time')]:
        yield emit(operation,f'Show {key} and {value} from {table} sorted by {field} descending',[source(),Node(id='n2',kind='sort',inputs=['n1'],order_by=[Order(expression=col('n1',field),descending=True)]),Node(id='n3',kind='project',inputs=['n2'],expressions=project('n2',[key,value]))],fields,f'SELECT {q(key)},{q(value)} FROM {q(table)} ORDER BY {q(field)} DESC',kind)
    yield emit('limit',f'Show first 2 records from {table} ordered by {key}',[source(),Node(id='n2',kind='sort',inputs=['n1'],order_by=[Order(expression=col('n1',key))]),Node(id='n3',kind='limit',inputs=['n2'],limit=2),Node(id='n4',kind='project',inputs=['n3'],expressions=project('n3',[key,value]))],fields,f'SELECT {q(key)},{q(value)} FROM {q(table)} ORDER BY {q(key)} LIMIT 2')
    yield emit('join',f'Show {label} and {value} from {table} joined to {lookup}',[source(),source('n2',lookup),Node(id='n3',kind='join',inputs=['n1','n2'],predicate=binary('eq',col('n1',fk),col('n2',key)),expressions=[N(name=label,expression=col('n2',label)),N(name=value,expression=col('n1',value))])],[(label,'string'),(value,'number')],f'SELECT b.{q(label)},a.{q(value)} FROM {q(table)} a JOIN {q(lookup)} b ON a.{q(fk)}=b.{q(key)}')
    yield emit('comparative',f'Show {group} totals above the average of group totals',[source(),grouped.model_copy(deep=True),Node(id='n3',kind='aggregate',inputs=['n2'],expressions=[N(name='reference',expression=aggregate('avg','n2','total'))]),Node(id='n4',kind='join',inputs=['n2','n3'],predicate=literal(True),expressions=project('n2',[group,'total'])+project('n3',['reference'])),Node(id='n5',kind='filter',inputs=['n4'],predicate=binary('gt',col('n4','total'),col('n4','reference')))],[(group,'string'),('total','number'),('reference','number')],f'WITH a AS (SELECT {q(group)} g,SUM({q(value)}) t FROM {q(table)} GROUP BY {q(group)}) SELECT g,t,(SELECT AVG(t) FROM a) FROM a WHERE t>(SELECT AVG(t) FROM a)','comparison')


def matrix(directory):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    os.environ['ATLAS_LOCAL_DATABASE_ROOT'] = str(directory)
    os.environ['ATLAS_RESULT_DIRECTORY'] = str(directory/'results')
    os.environ['ATLAS_QUERY_HISTORY_FILE'] = str(directory/'audit.jsonl')
    records = []
    for variant in range(3):
        names, connector, schema = fixtures(directory,variant)
        refs = {f's{i}':s.model_dump(mode='json') for i,(s,_) in enumerate(sorted(source_catalog(schema),key=lambda item:item[0].model_dump_json()))}
        try:
            for operation, question, plan, oracle in cases(names):
                record = {'schema_variant':variant,'operation':operation,'question':question,'requirements':[r.model_dump(mode='json') for r in plan.requirements], 'selected_sources':[n.source.model_dump(mode='json') for n in plan.nodes if n.source], 'canonical_ir':plan.model_dump(mode='json'),'verifier_input':{'schema':schema,'question':question}}
                started = perf_counter()
                report,original_context = verify_plan(plan,schema,question)
                record['verification'] = report.model_dump(mode='json')
                record['first_failure'] = None if report.verified else 'direct_ir_verification'
                if report.verified:
                    wire = compact_plan(plan,refs)
                    record['compact_proposal'] = wire
                    extractor = RequirementExtractor(None)
                    decoded = extractor._parse_proposal(json.dumps(wire),question,schema,[],[c.model_dump() for c in plan.question_clauses],plan.mode,sources=refs,previous=None,repairable=set())
                    record['expanded_ir'] = decoded.model_dump(mode='json')
                    check,decoded_context = verify_plan(decoded,schema,question)
                    record['reverification'] = check.model_dump(mode='json')
                    source_set = lambda p: sorted(n.source.model_dump_json() for n in p.nodes if n.source)
                    semantics = lambda p: [(r.kind,r.text,r.source_clause_ids,r.outputs) for r in p.requirements]
                    record['source_correct'] = source_set(plan)==source_set(decoded)
                    record['requirement_correct'] = semantics(plan)==semantics(decoded)
                    record['lineage_correct'] = original_context.shapes==decoded_context.shapes
                    if not check.verified: record['first_failure'] = 'compact_conversion'
                    elif not all(record[k] for k in ('source_correct','requirement_correct','lineage_correct')):
                        record['first_failure'] = 'compact_semantics'
                    else:
                        artifact = SQLCompiler().compile(decoded,schema,question=question)
                        verify_sql_artifact(artifact,decoded,schema,question=question)
                        result = verify_result(decoded,SQLExecutor(connector).execute(artifact.query,schema=schema['sql']['databases']['diagnostic']))
                        with sqlite3.connect(connector.database_name) as db: expected = db.execute(oracle).fetchall()
                        actual = [tuple(row[f.name] for f in decoded.contract.fields) for row in result['rows']]
                        ordered = operation in {'sort','date_sort','limit'}
                        correct = actual == expected if ordered else sorted(actual,key=repr) == sorted(expected,key=repr)
                        record.update(sql=artifact.query.model_dump(mode='json'),result=result,expected=expected,correct=correct)
                        if not correct: record['first_failure'] = 'result_correctness'
                record['seconds'] = perf_counter()-started
                records.append(record)
        finally: connector.close()
    return records


def live(output, source, operations=None):
    """Use configured models unchanged; checkpoint every completed real request."""
    from agent.llm_provider import LLMProvider
    from agent.orchestrator import DataAgent
    from agent.reasoning.engine import ReasoningEngine
    from connectors.excel_connector import ExcelConnector
    import config
    output = output.resolve()
    directory = output.parent / (output.stem+'-work')
    directory.mkdir(parents=True,exist_ok=True)
    os.environ['ATLAS_LOCAL_DATABASE_ROOT'] = str(directory)
    os.environ['ATLAS_DEBUG_ERRORS'] = '1'
    os.environ['ATLAS_RESULT_DIRECTORY'] = str(directory/'results')
    os.environ['ATLAS_QUERY_HISTORY_FILE'] = str(directory/'audit.jsonl')
    provider = LLMProvider()
    report = {'source':source,'models':{'reasoning':config.OLLAMA_SCHEMA_MODEL,'sql':config.OLLAMA_SQL_MODEL},'cases':[]}
    connector = None
    def checkpoint(): output.write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
    try:
        report['available_models'] = [m.model for m in provider.client.list().models]
        if source == 'workbook':
            workbooks = list((ROOT/'data/web_uploads').rglob('*.xlsx'))
            if len(workbooks)!=1: raise ValueError('Diagnostic requires one unambiguous uploaded workbook')
            sheets = ExcelConnector(workbooks[0]).load_all()
            if len(sheets)!=1: raise ValueError('Diagnostic requires one unambiguous workbook sheet')
            table, frame = next(iter(sheets.items()))
            agent = DataAgent(excel_sources=sheets)
            import pandas as pd
            labels = [name for name in frame.columns if pd.api.types.is_string_dtype(frame[name])][:2]
            measure = next(name for name in frame.columns if pd.api.types.is_float_dtype(frame[name]))
            questions = [(f'Show {" and ".join(labels)} from {table}',lambda rows: sorted(tuple(r[name] for name in labels) for r in rows)==sorted(frame[labels].itertuples(index=False,name=None))),
                (f'Calculate sum of {measure} from {table}',lambda rows: len(rows)==1 and abs(next(iter(rows[0].values()))-float(frame[measure].sum()))<0.001)]
        elif source == 'synthetic':
            names,connector,schema = fixtures(directory,0)
            agent = DataAgent(sql_connectors={'diagnostic':connector})
            def sql_correct(oracle):
                with sqlite3.connect(connector.database_name) as db: expected=db.execute(oracle).fetchall()
                return lambda rows: sorted([tuple(row.values()) for row in rows],key=repr)==sorted(expected,key=repr)
            order = ['retrieval','aggregation','numeric','grouping','comparative']
            selected = {operation:(question,sql_correct(oracle)) for operation,question,_,oracle in cases(names) if operation in order}
            if operations:
                order=[operation for operation in order if operation in operations]
            questions = [selected[operation] for operation in order]
            if operations == ['comparative']:
                question,_=questions[0]
                questions[0]=(f'Calculate SUM({names[4]}) per {names[3]} in {names[0]}. Calculate AVG of those per-{names[3]} sums. Return {names[3]}, total, and reference for groups where total > reference.',questions[0][1])
        else:
            from connectors.database_store import DatabaseStore
            with sqlite3.connect(config.DB_PATH) as db:
                saved = db.execute('SELECT id,user_id FROM database_connections').fetchall()
            if len(saved)!=1: raise ValueError('Diagnostic requires one unambiguous saved database connection')
            key,user = saved[0]
            connector = DatabaseStore().build_connector(user,key)
            metadata = connector.get_schema_metadata()
            agent = DataAgent(sql_connectors={key:connector})
            table = next(iter(metadata['tables']))
            questions = [(f'Show first 3 records from {table}',None),(f'Count rows in {table}',None)]
        agent.planner.llm = provider
        agent.reasoning_engine = ReasoningEngine(provider)
        report['schema'] = agent.build_schema_context(enrich=False)
        checkpoint()
        for question,correct in questions:
            started = perf_counter()
            plan,result,metrics = agent.ask(question,analysis_scope='system-diagnostic',authorization='system-diagnostic')
            record = {'question':question,'result':result,'performance':metrics,'seconds':perf_counter()-started}
            if isinstance(plan,AnalyticalPlan):
                record['requirements'] = [r.model_dump(mode='json') for r in plan.requirements]
                record['canonical_ir'] = plan.model_dump(mode='json')
            completed = result.get('verification',{}).get('status')=='VERIFIED'
            rows = result.get('rows',[])
            if completed and result.get('result_id'):
                from agent.runtime.result_store import ResultStore
                store = ResultStore()
                page = store.page(result['result_id'],'system-diagnostic',page_size=500)
                rows = list(page['rows'])
                for number in range(2,page['pagination']['total_pages']+1):
                    rows.extend(store.page(result['result_id'],'system-diagnostic',page=number,page_size=500)['rows'])
                record['complete_rows'] = rows
            record['correct'] = correct(rows) if completed and correct else None
            report['cases'].append(record)
            checkpoint()
            print(json.dumps({'question':question,'verified':completed,'correct':record['correct'],'error':result.get('error'),'seconds':record['seconds']}),flush=True)
            if not completed or record['correct'] is False: break
    except Exception as exc:
        report['blocker'] = {'type':type(exc).__name__,'message':str(exc)[:1400]}
        checkpoint()
        print(json.dumps(report['blocker']),flush=True)
    finally:
        if connector: connector.close()
        provider.client._client.close()
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--live',choices=['workbook','synthetic','saved-sql'])
    parser.add_argument('--operations',nargs='+',choices=['retrieval','aggregation','numeric','grouping','comparative'])
    args = parser.parse_args()
    if args.live:
        live(args.output,args.live,args.operations)
        sys.exit()
    records = matrix(args.output.parent/(args.output.stem+'-work'))
    args.output.write_text(json.dumps(records,indent=2,default=str),encoding='utf8')
    print(json.dumps({'cases':len(records),'passed':sum(r.get('correct',False) for r in records),'failures':[(r['schema_variant'],r['operation'],r['first_failure']) for r in records if r['first_failure']]}))
