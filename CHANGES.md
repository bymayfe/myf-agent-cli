# Patch: layatest5 kok neden - repomap field adlarini gormuyordu

## Neden
codebase_graph.py'nin AST tarayicisi sinif govdesinde SADECE
FunctionDef/AsyncFunctionDef (metot) yakaliyordu, AnnAssign (tipli field
tanimi, ornegin `password_hash: str`) hic yakalanmiyordu. Bu, QA/Developer'a
giden repomap'te dataclass/model alanlarinin GORUNMEDIGI anlamina geliyordu.
layatest5'te User(password=...) cagrisinin gercek alan password_hash iken
neden yanlis yazildigi bunun dogrudan kaniti: model, olmayan bir bilgiye
"dikkat edemedi".

## Degisiklik
`agent_system/engines/codebase_graph.py::CodebaseGraphEngine` AST donguesune
`ast.AnnAssign` (Name hedefli) dali eklendi. Artik repomap ciktisi:

  class User:
    field username: str
    field password_hash: str
    field id: int
    def some_method(self, ...)

seklinde hem field hem metot listesini birlikte gosteriyor. Bu, `qa_tester`
ve `developer` rollerinin zaten expects_input listesinde `repomap` oldugu
icin EK BIR PROMPT KURALI GEREKMEDEN otomatik olarak QA/Developer'in
prompt'una gidiyor.

## Test
Sentetik bir dataclass + servis sinifiyla yerinde test edildi (bu oturumun
gecmisinde) - field ve metot adlari dogru sekilde cikariliyor. py_compile OK.

## Hala acik birakilan: eksik CRUD metotlari (create_user/delete_user yok)
Bu, "veri gosterilmiyor" degil "gosterilen veri yok sayiliyor" turu bir
sorun - QA zaten dogru metot listesini (register/login) goruyordu ve yine
de olmayan metotlari cagirdi. Bunun mekanik cozumu, mevcut MISSING_FILES
geri bildirim mekanizmasinin (main.py) metot seviyesine genisletilmesi
olur, ama bunun icin Architect/PM ciktisinin (su an duz metin) her servis
icin somut bir "gerekli metotlar" listesi uretmesi lazim - bu daha buyuk
bir degisiklik, karar sizin.
