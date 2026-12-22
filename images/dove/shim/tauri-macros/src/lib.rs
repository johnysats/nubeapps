//! `#[tauri::command]` y `generate_handler!` para el tauri falso: en vez de atar la funcion al
//! webview, generan un envoltorio que recibe los argumentos como JSON y devuelve JSON.
use proc_macro::TokenStream;
use quote::{format_ident, quote};
use syn::{parse_macro_input, punctuated::Punctuated, FnArg, ItemFn, Pat, Token, Type};

/// `sat_per_vb` -> `satPerVb`: tauri le habla en camelCase al JavaScript.
fn camel(name: &str) -> String {
    let mut out = String::new();
    let mut up = false;
    for c in name.chars() {
        if c == '_' {
            up = true;
        } else if up {
            out.extend(c.to_uppercase());
            up = false;
        } else {
            out.push(c);
        }
    }
    out
}

#[proc_macro_attribute]
pub fn command(attr: TokenStream, item: TokenStream) -> TokenStream {
    let is_async = attr.to_string().contains("async");
    let f = parse_macro_input!(item as ItemFn);
    let name = &f.sig.ident;
    let wrapper = format_ident!("__cmd__{}", name);
    let mut args = Vec::new();
    for arg in &f.sig.inputs {
        let FnArg::Typed(arg) = arg else { panic!("un comando no lleva self") };
        let Type::Path(ty) = &*arg.ty else { panic!("tipo de argumento no soportado en {name}") };
        let kind = ty.path.segments.last().unwrap().ident.to_string();
        args.push(match kind.as_str() {
            "AppHandle" => quote!(handle.clone()),
            "State" => quote!(::tauri::Manager::state(handle)),
            _ => {
                let Pat::Ident(pat) = &*arg.pat else { panic!("argumento sin nombre en {name}") };
                let key = camel(&pat.ident.to_string());
                let ty = &arg.ty;
                quote!(::tauri::ipc::arg::<#ty>(args, #key)?)
            }
        });
    }
    // Un comando sin (async) corre en el hilo principal de tauri, uno a la vez.
    let turn = if is_async { quote!() } else { quote!(let _turn = ::tauri::ipc::main_thread();) };
    quote! {
        #f
        #[doc(hidden)]
        #[allow(non_snake_case)]
        fn #wrapper(handle: &::tauri::AppHandle, args: &::tauri::ipc::Args) -> ::tauri::ipc::Reply {
            #[allow(unused_imports)]
            use ::tauri::ipc::{ViaResult, ViaValue};
            #turn
            let out = #name(#(#args),*);
            (&out).reply()
        }
    }
    .into()
}

#[proc_macro]
pub fn generate_handler(input: TokenStream) -> TokenStream {
    let names = parse_macro_input!(input with Punctuated::<syn::Ident, Token![,]>::parse_terminated);
    let arms = names.iter().map(|n| {
        let (text, wrapper) = (n.to_string(), format_ident!("__cmd__{}", n));
        quote!(#text => Some(#wrapper(handle, args)))
    });
    quote! {
        |name: &str, handle: &::tauri::AppHandle, args: &::tauri::ipc::Args| match name {
            #(#arms,)*
            _ => None,
        }
    }
    .into()
}
